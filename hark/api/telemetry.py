"""Journal, Privacy Export/Delete, Call Event Logs & Latency Telemetry domain router."""

from __future__ import annotations

import asyncio
import datetime as _dt
import io
import json
from pathlib import Path
import re
import sys
from typing import Any, Callable, Optional

from hark.core import privacy as _privacy_core
from hark.http import HttpError, Router, stream_response


def _privacy():
    return sys.modules.get("hark_privacy") or _privacy_core


def _event_ms(value: Any) -> Optional[int]:
    try:
        return int(value) or None
    except (TypeError, ValueError):
        return None


def _event_code(code: Any, detail: Any, status: str) -> str:
    """A closed-set failure code. Caller text is classified and dropped, never stored."""
    explicit = str(code or "").strip()
    if explicit:
        return re.sub(r"[^a-z_]", "", explicit.lower())[:40]
    if status != "error":
        return ""
    from hark.core import policy as policy_mod

    return policy_mod.error_code(str(detail or ""))


def _event_detail(detail: Any, status: str, code: str = "") -> str:
    """Human-readable sentence for the on-screen log. The file log never stores caller text."""
    if status == "ok":
        return ""
    from hark.core import policy as policy_mod
    from hark.tools.registry import _scan_args_for_secrets

    text = str(detail or "").strip()
    if text and not _scan_args_for_secrets({"detail": text}, policy_mod.secret_block_reason) and not policy_mod.secret_block_reason(text):
        text = re.sub(r"\S+://\S+", "<url>", text)
        text = re.sub(r"(?<![\w.-])((?:[A-Za-z]:[\\/]|/(?:home|Users|private|tmp|var|etc)/)[^\s'\"<>]*)", "<path>", text)
        return " ".join(text.split())[:200]
    return policy_mod.ERROR_CODE_LABELS.get(str(code or "").strip(), "error")


def _read_recent_events(core: Any, limit: int) -> list[dict[str, Any]]:
    """Most recent log rows with a closed-set label added. Caller text is never read back."""
    path = Path(core._home()) / "hark" / "events.jsonl"
    if path.is_symlink() or not path.is_file():
        return []
    take = max(1, min(int(limit or 50), 500))
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-take:]
    except OSError:
        return []
    from hark.core import policy as policy_mod

    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "")[:40]
        code = _event_code(row.get("code"), "", status)
        event = {
            "ts": str(row.get("ts") or "")[:64],
            "event": str(row.get("event") or "")[:40],
            "tool": str(row.get("tool") or "")[:60],
            "status": status,
            "code": code,
            "detail": "" if status == "ok" else policy_mod.ERROR_CODE_LABELS.get(code, "error"),
            "ms": _event_ms(row.get("ms")),
            "first_audio_ms": _event_ms(row.get("first_audio_ms")),
            "tool_wait_ms": _event_ms(row.get("tool_wait_ms")),
            "job": str(row.get("job") or "")[:40],
            "session": str(row.get("session") or "")[:80],
            "verified": row.get("verified") if isinstance(row.get("verified"), bool) else None,
        }
        out.append({k: v for k, v in event.items() if v not in ("", None)})
    return out


def _privacy_activity_files(core: Any) -> list[tuple[str, Path]]:
    home = Path(core._home())
    continuity_path = Path(core._memory()._continuity_store_path())
    return [("events.jsonl", home / "hark" / "events.jsonl"), ("sessions.jsonl", continuity_path)]


def _append_events(core: Any, events: list[dict[str, Any]]) -> None:
    if not events:
        return
    try:
        path = Path(core._home()) / "hark" / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            return
        _privacy().sanitize_event_log(path)
        with path.open("a", encoding="utf-8") as handle:
            for event in events:
                file_event = {k: v for k, v in event.items() if k != "detail"}
                handle.write(json.dumps({k: v for k, v in file_event.items() if v not in ("", None)},
                                        ensure_ascii=False) + "\n")
        try:
            path.chmod(0o600)
        except OSError:
            pass
        core.trim_event_log(path)
    except OSError as exc:
        core.logger.debug("hark: event log unwritable (%s)", exc)


def build_telemetry_router(core_fn: Callable[[], Any]) -> Router:
    """Register `/journal*`, `/privacy/*`, `/log`, and `/telemetry` routes on a standalone Router."""
    r = Router()

    @r.get("/journal")
    async def get_journal() -> dict[str, Any]:
        """What the last call left running or finished, plus persistent Call Continuity digests."""
        core = core_fn()
        state = await asyncio.to_thread(core.journal_state)
        digests = await asyncio.to_thread(core.recent_call_digests, 6)
        return {"ok": True, **state, "digests": digests}

    @r.post("/journal/note")
    async def post_journal_note(body: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, **await asyncio.to_thread(core_fn().journal_note, body or {})}

    @r.get("/privacy/data")
    async def get_privacy_data() -> dict[str, Any]:
        priv = _privacy()
        files = _privacy_activity_files(core_fn())
        try:
            await asyncio.to_thread(priv.sanitize_event_log, files[0][1])
        except OSError:
            raise HttpError(503, "Could not safely sanitize the legacy activity log.") from None
        manifest = await asyncio.to_thread(priv.activity_manifest, files)
        return {"ok": True, "files": manifest, "notice": "MemCore journal copies are managed separately."}

    @r.get("/privacy/export")
    async def get_privacy_export():
        priv = _privacy()
        files = _privacy_activity_files(core_fn())
        try:
            await asyncio.to_thread(priv.sanitize_event_log, files[0][1])
        except OSError:
            raise HttpError(503, "Could not safely sanitize the legacy activity log.") from None
        try:
            payload = await asyncio.to_thread(priv.export_activity, files)
        except ValueError as exc:
            raise HttpError(413, str(exc)) from None
        return stream_response(
            io.BytesIO(payload),
            media_type="application/zip",
            headers={"Content-Disposition": "attachment; filename=hark-activity-export.zip"},
        )

    @r.delete("/privacy/activity")
    async def delete_privacy_activity() -> dict[str, Any]:
        priv = _privacy()
        deleted, bytes_removed = await asyncio.to_thread(priv.delete_activity, _privacy_activity_files(core_fn()))
        return {
            "ok": True,
            "deleted": deleted,
            "bytes_removed": bytes_removed,
            "notice": "MemCore journal copies are not deleted.",
        }

    @r.post("/log")
    async def log_tool_call(body: dict[str, Any]) -> dict[str, Any]:
        """Record events from a real call so a call can be measured after the fact."""
        core = core_fn()
        body = body if isinstance(body, dict) else {}
        batch = body.get("events")
        rows = batch if isinstance(batch, list) else [body]
        events = []
        for row in rows[:200]:
            row = row if isinstance(row, dict) else {}
            name = str(row.get("tool") or row.get("name") or "")[:60]
            status = str(row.get("status") or "")[:40]
            row_code = _event_code(row.get("code"), row.get("detail"), status)
            events.append({
                "ts": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "event": str(row.get("event") or ("tool.call" if name else "log"))[:40],
                "tool": name,
                "status": status,
                "code": row_code,
                "detail": _event_detail(row.get("detail"), status, row_code),
                "verified": row.get("verified") if isinstance(row.get("verified"), bool) else None,
                "ms": _event_ms(row.get("ms")),
                "first_audio_ms": _event_ms(row.get("first_audio_ms")),
                "tool_wait_ms": _event_ms(row.get("tool_wait_ms")),
                "job": str(row.get("job") or "")[:40],
                "session": str(row.get("session") or "")[:80],
            })
        await asyncio.to_thread(_append_events, core, events)
        for event in events[:20]:
            if event["tool"]:
                core.logger.info("%s: tool call %s", core.PLUGIN_ID, event["tool"])
        return {"ok": True, "count": len(events)}

    @r.get("/log")
    async def get_log(limit: int = 50) -> dict[str, Any]:
        """Recent call events for the on-screen log. Detail comes only from the closed code set."""
        return {"ok": True, "events": await asyncio.to_thread(_read_recent_events, core_fn(), limit)}

    @r.get("/telemetry")
    async def get_telemetry(limit: int = 200) -> dict[str, Any]:
        from hark.core.telemetry import latency_summary
        return {"ok": True, "summary": await asyncio.to_thread(latency_summary, limit)}

    @r.post("/telemetry")
    async def post_telemetry(body: dict[str, Any]) -> dict[str, Any]:
        from hark.core.telemetry import record_metric
        body = body if isinstance(body, dict) else {}
        kind = str(body.get("kind") or "").strip()
        if not kind:
            raise HttpError(400, "kind is required")
        try:
            ms = float(body.get("ms"))
        except (TypeError, ValueError):
            raise HttpError(400, "ms must be a number")
        row = await asyncio.to_thread(
            record_metric, kind, ms, meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
        )
        return {"ok": True, "metric": row}

    return r
