"""Orb Drop, Point & Ask, and Floating Desktop Overlay domain router."""

from __future__ import annotations

import asyncio
import base64
import importlib
import io
from pathlib import Path
from typing import Any, Callable, Optional
import xml.etree.ElementTree as ET
import zipfile

from hark.http import HttpError, Router

_MAX_DROP_BYTES = 8 * 1024 * 1024
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})


def _extract_docx_bytes(raw: bytes) -> str:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))
    paras = [t for p in root.iter(f"{ns}p") if (t := "".join(n.text or "" for n in p.iter(f"{ns}t")).strip())]
    return "\n".join(paras)


def _summarize_drop(files_info: list[dict[str, Any]], prompt: str = "") -> str:
    if not files_info:
        return "No readable files were dropped."
    parts: list[str] = []
    for item in files_info[:5]:
        name = item.get("name") or Path(str(item.get("path") or "file")).name
        if item.get("kind") == "image":
            parts.append(f"Image '{name}' ({item.get('bytes', 0)} bytes, {item.get('mime', 'image')})")
        else:
            lines = int(item.get("lines") or 0)
            preview = str(item.get("preview") or "").strip().replace("\n", " ")[:180]
            piece = f"{name} ({lines} lines)"
            if preview:
                piece += f": {preview}"
            parts.append(piece)
    summary = " | ".join(parts)
    if prompt:
        summary = f"[{prompt[:100]}] {summary}"
    return summary[:600]


def _orb_drop_sync(core: Any, body: dict[str, Any]) -> dict[str, Any]:
    from hark.tools.files import fs_read, is_secret_path

    raw_paths = body.get("paths")
    paths = [str(p).strip() for p in raw_paths if str(p).strip()] if isinstance(raw_paths, list) else []
    name = str(body.get("name") or "").strip()
    content_b64 = str(body.get("content_b64") or "").strip()
    mime = str(body.get("mime") or "").strip().lower()
    prompt = str(body.get("prompt") or "").strip()
    want_mission = bool(body.get("start_mission", False))

    if not paths and not content_b64:
        raise ValueError("paths or content_b64 is required")

    for p in paths[:10]:
        if is_secret_path(p):
            msg = f"Access denied by secret blocklist: {p}"
            core.PROGRESS_BUS.emit("orb", "fail", msg, pct=100, status="error", meta={"gesture": "fail"})
            raise PermissionError(msg)
    if name and is_secret_path(name):
        msg = f"Access denied by secret blocklist: {name}"
        core.PROGRESS_BUS.emit("orb", "fail", msg, pct=100, status="error", meta={"gesture": "fail"})
        raise PermissionError(msg)

    label = f"{len(paths)} file(s)" if paths else (name or "uploaded file")
    core.PROGRESS_BUS.emit("orb", "scanning", f"Scanning {label}...", pct=20, status="working", meta={"gesture": "scanning"})

    settings = core.load_settings()
    fs_ctx = {
        "project_root": str(settings.get("project_root") or ""),
        "fs_access_mode": str(settings.get("fs_access_mode") or "user_home"),
    }
    files_info: list[dict[str, Any]] = []
    errors: list[str] = []

    for p in paths[:10]:
        res = fs_read(p, offset=1, limit=250, ctx=fs_ctx)
        if "error" in res:
            err = str(res["error"])
            if "secret blocklist" in err.lower():
                core.PROGRESS_BUS.emit("orb", "fail", err, pct=100, status="error", meta={"gesture": "fail"})
                raise PermissionError(err)
            errors.append(f"{Path(p).name}: {err}")
            continue
        text = str(res.get("text") or "")
        files_info.append({
            "path": str(res.get("path") or p),
            "name": Path(str(res.get("path") or p)).name,
            "kind": "text",
            "lines": int(res.get("lines") or 0),
            "bytes": len(text.encode("utf-8")),
            "preview": text[:400],
        })

    if content_b64:
        try:
            raw = base64.b64decode(content_b64, validate=True)
        except Exception:
            core.PROGRESS_BUS.emit("orb", "fail", "Invalid base64 upload", pct=100, status="error", meta={"gesture": "fail"})
            raise ValueError("content_b64 is not valid base64") from None
        if len(raw) > _MAX_DROP_BYTES:
            core.PROGRESS_BUS.emit("orb", "fail", "Dropped file exceeds 8 MB limit", pct=100, status="error", meta={"gesture": "fail"})
            raise ValueError("Uploaded file exceeds 8 MB limit")
        fname = name or "dropped-file"
        ext = Path(fname).suffix.lower()
        if mime.startswith("image/") or ext in _IMAGE_EXTS:
            files_info.append({
                "name": fname,
                "kind": "image",
                "mime": mime or f"image/{ext.lstrip('.') or 'png'}",
                "bytes": len(raw),
            })
        elif ext == ".docx":
            try:
                text = _extract_docx_bytes(raw)
            except Exception as exc:
                core.PROGRESS_BUS.emit("orb", "fail", str(exc)[:120], pct=100, status="error", meta={"gesture": "fail"})
                raise ValueError(f"Could not read .docx upload: {exc}") from None
            files_info.append({
                "name": fname,
                "kind": "text",
                "lines": len(text.splitlines()),
                "bytes": len(raw),
                "preview": text[:400],
            })
        else:
            if b"\x00" in raw[:4096]:
                files_info.append({
                    "name": fname,
                    "kind": "binary",
                    "mime": mime or "application/octet-stream",
                    "bytes": len(raw),
                    "preview": f"Binary file ({len(raw)} bytes)",
                })
            else:
                text = raw.decode("utf-8", errors="replace")
                files_info.append({
                    "name": fname,
                    "kind": "text",
                    "lines": len(text.splitlines()),
                    "bytes": len(raw),
                    "preview": text[:400],
                })

    if not files_info:
        err_msg = "; ".join(errors) or "Could not read dropped file(s)"
        core.PROGRESS_BUS.emit("orb", "fail", err_msg[:140], pct=100, status="error", meta={"gesture": "fail"})
        return {"ok": False, "summary": err_msg, "files": [], "mission_id": "", "errors": errors}

    summary = _summarize_drop(files_info, prompt=prompt)
    mission_id = ""
    if want_mission:
        goal = f"{prompt or 'Inspect dropped file(s)'}: {summary}"
        mission_id = core.start_mission(goal)

    core.PROGRESS_BUS.emit(
        "orb",
        "pass",
        summary[:140],
        pct=100,
        status="done",
        meta={"gesture": "pass", "files": [f.get("name", "") for f in files_info], "mission_id": mission_id},
    )
    return {"ok": True, "summary": summary, "files": files_info, "mission_id": mission_id}


def _point_ask_sync(core: Any, body: dict[str, Any]) -> dict[str, Any]:
    from hark.tools.vision import capture_smart

    prompt = str(body.get("prompt") or "").strip()
    core.PROGRESS_BUS.emit(
        "orb", "scanning", "Point & Ask: capturing cursor crop...", pct=20, status="working", meta={"gesture": "scanning"}
    )
    try:
        cap = capture_smart(mode="cursor")
    except Exception as exc:
        err = str(exc) or type(exc).__name__
        core.PROGRESS_BUS.emit("orb", "fail", err[:140], pct=100, status="error", meta={"gesture": "fail"})
        return {
            "ok": False,
            "mode": "cursor",
            "window": "",
            "bytes": 0,
            "image": "",
            "error": err,
        }
    window = str(cap.get("window") or "")
    nbytes = int(cap.get("bytes") or 0)
    image = str(cap.get("image") or "")
    mime = str(cap.get("mime") or "image/jpeg")
    core.PROGRESS_BUS.emit(
        "orb",
        "pass",
        f"Cursor crop ready ({window or 'screen'})",
        pct=100,
        status="done",
        meta={"gesture": "pass", "mode": "cursor", "window": window, "bytes": nbytes},
    )
    return {
        "ok": True,
        "mode": "cursor",
        "window": window,
        "bytes": nbytes,
        "image": image,
        "mime": mime,
        **({"prompt": prompt} if prompt else {}),
    }


def answer_overlay_approval(
    core: Any,
    approval_id: str,
    approve: bool,
    *,
    answer_approval_fn: Callable[..., dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Answer a pending approval from the native Floating Orb with a single-use proof."""
    try:
        sid = "native_overlay"
        issued = core.APPROVAL_QUEUE.issue_proof(approval_id, session_id=sid, approve=bool(approve))
        return answer_approval_fn(
            core, approval_id, bool(approve), source="ui_click",
            proof=issued["proof"], session_id=sid,
        )
    except (KeyError, ValueError, PermissionError):
        return None


def _toggle_overlay_sync(
    core: Any,
    enabled: Optional[bool] = None,
    *,
    answer_approval_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Lazily import hark.overlay ONLY when toggled so 0 RAM is consumed when unused."""
    try:
        overlay_mod = importlib.import_module("hark.overlay")
    except Exception as exc:
        return {"ok": False, "running": False, "error": f"Floating overlay unavailable: {exc}"}

    ctrl = getattr(overlay_mod, "OVERLAY", None)
    if ctrl is None:
        ctrl = overlay_mod.FloatingOrbOverlay()
        overlay_mod.OVERLAY = ctrl

    if getattr(ctrl, "on_drop", None) is None:
        ctrl.on_drop = lambda paths: _orb_drop_sync(core, {"paths": paths})
    if getattr(ctrl, "on_toggle_call", None) is None:
        ctrl.on_toggle_call = lambda: (
            core.COMMAND_BUS.push("toggle_call", source="overlay")
            if getattr(core, "COMMAND_BUS", None) is not None
            else None
        )
    if getattr(ctrl, "on_approval", None) is None:
        ctrl.on_approval = lambda aid, approve: answer_overlay_approval(
            core, aid, approve, answer_approval_fn=answer_approval_fn,
        )

    try:
        if enabled is True:
            ctrl.start()
        elif enabled is False:
            ctrl.stop()
        else:
            ctrl.toggle()
        running = bool(ctrl.is_running())
    except Exception as exc:
        return {"ok": False, "running": False, "error": str(exc)}

    try:
        core.save_settings({"orb_floating": running})
    except Exception:
        pass
    return {"ok": True, "running": running}


def build_orb_router(
    core_fn: Callable[[], Any],
    answer_approval_fn: Callable[..., dict[str, Any]],
) -> Router:
    """Register `/orb/*` endpoints on a standalone Router."""
    r = Router()

    @r.post("/orb/drop")
    async def post_orb_drop(body: dict[str, Any]) -> dict[str, Any]:
        """Accept dropped file path(s) or base64 uploads on the Floating/Studio Orb (secret-guarded)."""
        body = body if isinstance(body, dict) else {}
        try:
            return await asyncio.to_thread(_orb_drop_sync, core_fn(), body)
        except PermissionError as exc:
            raise HttpError(403, str(exc)) from None
        except ValueError as exc:
            raise HttpError(400, str(exc)) from None

    @r.post("/orb/point_ask")
    async def post_orb_point_ask(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Capture Cursor Focus Crop for Point & Ask (gracefully handles headless environments)."""
        payload = body if isinstance(body, dict) else {}
        return await asyncio.to_thread(_point_ask_sync, core_fn(), payload)

    @r.post("/orb/overlay/toggle")
    async def post_orb_overlay_toggle(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Lazily start or stop the always-on-top Floating Desktop Orb (0 RAM until turned on)."""
        payload = body if isinstance(body, dict) else {}
        enabled = bool(payload["enabled"]) if "enabled" in payload and payload["enabled"] is not None else None
        return await asyncio.to_thread(
            _toggle_overlay_sync, core_fn(), enabled, answer_approval_fn=answer_approval_fn,
        )

    return r
