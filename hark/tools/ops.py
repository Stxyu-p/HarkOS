"""Canonical v3 tool dispatchers: files, shell, act, screen, mission."""

from __future__ import annotations

import hashlib
from pathlib import Path
import sys
from typing import Any, Callable, Optional

from hark.tools.registry import noop_emit as _noop_emit


def _resolve_core(core_resolver: Optional[Callable[[], Any]]) -> Any:
    return core_resolver() if callable(core_resolver) else sys.modules.get("hark_core")


def _verify_written(_args: dict[str, Any], result: dict[str, Any], _ctx: dict[str, Any]) -> Optional[dict[str, Any]]:
    if result.get("status") != "applied" or not result.get("digest"):
        return None
    try:
        actual = hashlib.sha256(Path(str(result.get("path") or "")).read_text(
            encoding="utf-8", errors="replace").encode("utf-8")).hexdigest()
    except OSError as exc:
        return {"ok": False, "error": f"could not re-read the file: {exc}"}
    return {"ok": actual == result["digest"], "digest_matches": actual == result["digest"]}


def _files_mutating(args: dict[str, Any], _context: dict[str, Any]) -> bool:
    action = str(args.get("action") or "list").strip().lower()
    if action not in {"list", "find", "read", "grep", "write", "undo", "edit", "mkdir", "move"}:
        return False
    if action == "mkdir":
        return bool(str(args.get("path") or "").strip())
    if action == "move":
        return bool(str(args.get("path") or "").strip() and str(args.get("dst") or "").strip())
    if action in {"write", "undo", "edit"} and not str(args.get("path") or "").strip():
        return False
    if action in {"write", "edit"}:
        mode = str(args.get("mode") or "edit").strip().lower()
        if mode not in {"edit", "create", "append"}:
            return False
        try:
            from hark.tools.files import _apply_hunks, resolve_scoped_path

            target = resolve_scoped_path(str(args.get("path") or ""), _context, for_write=True)
        except Exception:
            return False
        if mode == "edit":
            if not target.is_file():
                return False
            try:
                original = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return False
            edits = args.get("edits") if isinstance(args.get("edits"), list) else None
            _updated, err = _apply_hunks(
                original, mode,
                str(args.get("old") or ""), str(args.get("new") or ""), edits,
            )
            if err:
                return False
    return action not in {"list", "find", "read", "grep"}


def _heal_into_project(raw_path: str, ctx: dict[str, Any]) -> tuple[str, list[str]]:
    root = str(ctx.get("project_root") or "").strip()
    if not root or Path(raw_path).is_absolute():
        return "", []
    base = Path(root)
    try:
        if not base.is_dir():
            return "", []
    except OSError:
        return "", []
    hits: list[str] = []
    for child in sorted(base.iterdir()):
        try:
            if not child.is_dir() or child.is_symlink():
                continue
            cand = child / raw_path
            if cand.exists():
                hits.append(str(cand))
        except OSError:
            continue
    if not hits:
        return "", []

    def _mtime(p: str) -> float:
        try:
            return Path(p).stat().st_mtime
        except OSError:
            return 0.0

    hits.sort(key=_mtime, reverse=True)
    return hits[0], hits[1:5]


def v3_files(
    args: dict[str, Any],
    context: Optional[dict[str, Any]] = None,
    *,
    core_resolver: Optional[Callable[[], Any]] = None,
    emit_progress_fn: Optional[Callable[..., None]] = None,
) -> dict[str, Any]:
    """Canonical v3 multi-root file tool backed by hark.tools.files."""
    from hark.tools import files as fs_mod

    core = _resolve_core(core_resolver)
    emit = emit_progress_fn if callable(emit_progress_fn) else _noop_emit
    settings = core.load_settings() if core is not None else {}
    ctx = dict(context or {})
    if core is not None and not ctx.get("project_root"):
        pr = core._project_root()
        if pr is not None:
            ctx["project_root"] = str(pr)
    ctx.setdefault("fs_access_mode", str(settings.get("fs_access_mode") or "user_home"))
    action = str(args.get("action") or "list").strip().lower()
    if action == "edit":
        action = "write"
        args = {**args, "mode": str(args.get("mode") or "edit").strip().lower() or "edit"}
    raw_path = str(args.get("path") or "").strip()
    if action in {"read", "write", "undo", "mkdir"} and not raw_path:
        return {"error": f"files action='{action}' requires path.", "code": "missing_arg"}
    if action == "move" and (not raw_path or not str(args.get("dst") or "").strip()):
        return {"error": "files action='move' requires path and dst.", "code": "missing_arg"}
    healed_from: Optional[str] = None
    fuzzy_suggestions: list[str] = []
    if raw_path and action in {"list", "find", "read", "grep"} and ctx.get("project_root"):
        pr_path = Path(str(ctx["project_root"]))
        cand = Path(raw_path)
        if not cand.is_absolute() and not (pr_path / cand).exists():
            from hark.tools.self_inspect import resolve_fuzzy_workspace_path
            dct = core.get_evolution_engine().load_dictionary() if core is not None else {}
            resolved, fuzzy_suggestions = resolve_fuzzy_workspace_path(raw_path, pr_path, dictionary=dct)
            if resolved is not None:
                healed_from = raw_path
                raw_path = str(resolved)
            else:
                healed, options = _heal_into_project(raw_path, ctx)
                if healed:
                    healed_from = raw_path
                    raw_path = healed
                    fuzzy_suggestions = options
    emit("files", f"files.{action}", str(raw_path or args.get("pattern") or ""), pct=30)

    if action == "list":
        res = fs_mod.fs_list(
            path=raw_path,
            depth=int(args.get("depth") or 2),
            include_hidden=bool(args.get("include_hidden", False)),
            ctx=ctx,
            offset=int(args.get("offset") or 0),
        )
    elif action == "find":
        pat = str(args.get("pattern") or args.get("glob") or "")
        res = fs_mod.fs_find(
            pattern=pat,
            root=str(raw_path or args.get("root") or ""),
            limit=int(args.get("limit") or 40),
            ctx=ctx,
            content=bool(args.get("content", True)),
        )
    elif action == "read":
        res = fs_mod.fs_read(
            path=raw_path,
            offset=int(args.get("offset") or 1),
            limit=int(args.get("limit") or 400),
            ctx=ctx,
        )
    elif action == "grep":
        res = fs_mod.fs_grep(
            pattern=str(args.get("pattern") or ""),
            root=str(raw_path or args.get("root") or ""),
            glob=str(args.get("glob") or "*"),
            ignore_case=bool(args.get("ignore_case", True)),
            limit=int(args.get("limit") or 30),
            ctx=ctx,
        )
    elif action == "write":
        mode = str(args.get("mode") or "edit").strip().lower()
        old_txt = str(args.get("old") or "")
        new_txt = str(args.get("new") or "")
        edits = args.get("edits") if isinstance(args.get("edits"), list) else None
        res = fs_mod.fs_write(
            path=str(args.get("path") or ""),
            mode=mode,
            old=old_txt,
            new=new_txt,
            edits=edits,
            ctx=ctx,
        )
        if res.get("status") == "needs_approval":
            res = {
                **res,
                "summary": f"Write {Path(str(res.get('path') or args.get('path') or '')).name} ({mode})",
                "detail": str(res.get("diff") or ""),
                "approval_ctx": {"expected_digest": res.get("digest")},
            }
    elif action == "undo":
        res = fs_mod.fs_undo(path=str(args.get("path") or ""), ctx=ctx)
    elif action == "mkdir":
        res = fs_mod.fs_mkdir(path=str(args.get("path") or ""), ctx=ctx)
        if res.get("status") == "needs_approval":
            res = {**res, "summary": f"Create folder {Path(str(res.get('path') or args.get('path') or '')).name}",
                   "detail": f"Create directory: {res.get('path')}"}
    elif action == "move":
        res = fs_mod.fs_move(str(args.get("path") or ""), str(args.get("dst") or ""), ctx=ctx)
        if res.get("status") == "needs_approval":
            res = {**res, "summary": f"Move {Path(str(res.get('path') or '')).name} -> {Path(str(res.get('dst') or '')).name}",
                   "detail": f"Move {res.get('path')} to {res.get('dst')}"}
    else:
        return {"error": "files action must be list, find, read, grep, write, undo, mkdir, or move (edit is accepted as write with mode=edit)."}

    if isinstance(res, dict):
        if healed_from and "error" not in res:
            res = {**res, "resolved_from": healed_from}
            if fuzzy_suggestions:
                res["other_matches"] = fuzzy_suggestions
        elif "error" in res and fuzzy_suggestions:
            res = {**res, "suggestions": fuzzy_suggestions, "error": f"{res['error']} Did you mean: {', '.join(fuzzy_suggestions)}?"}

    emit("files", f"files.{action}", "done", pct=100, status="error" if "error" in res else "done")
    return res


def _shell_mutating(args: dict[str, Any], _ctx: dict[str, Any]) -> bool:
    from hark.core.policy import classify_shell_command

    return bool(classify_shell_command(str(args.get("command") or ""))["mutating"])


def v3_shell(
    args: dict[str, Any],
    context: Optional[dict[str, Any]] = None,
    *,
    core_resolver: Optional[Callable[[], Any]] = None,
    emit_progress_fn: Optional[Callable[..., None]] = None,
) -> dict[str, Any]:
    """Canonical Windows shell runner backed by hark.tools.shell.win_run."""
    from hark.tools import shell as shell_mod

    core = _resolve_core(core_resolver)
    emit = emit_progress_fn if callable(emit_progress_fn) else _noop_emit
    ctx = dict(context or {})
    if core is not None and not ctx.get("project_root"):
        pr = core._project_root()
        if pr is not None:
            ctx["project_root"] = str(pr)
    ctx.setdefault("enforce_approval_gate", False)

    cmd = str(args.get("command") or "").strip()
    cwd = str(args.get("cwd") or "").strip() or None
    sh_name = str(args.get("shell") or "powershell").strip()
    try:
        timeout = float(str(args.get("timeout") or shell_mod.DEFAULT_TIMEOUT_S).strip().rstrip("s"))
    except (TypeError, ValueError):
        return {"error": "timeout must be a number of seconds, for example 30.", "code": "invalid_arg"}
    emit("shell", "shell.run", cmd[:100], pct=25)

    res = shell_mod.win_run(cmd, cwd=cwd, shell=sh_name, timeout=timeout, ctx=ctx)

    if core is not None and res.get("output"):
        try:
            trinity = core.get_trinity()
            tt = trinity.get("trimtok")
            if tt is not None and tt.enabled and tt.available():
                folded = tt.compress_output(str(res["output"]), kind="terminal")
                if folded.get("compressed"):
                    res["output"] = folded["text"]
                    res["trimtok_compressed"] = True
        except Exception:
            pass

    emit("shell", "shell.done", cmd[:80], pct=100, status="done" if res.get("ok") else "error")
    return res


def _act_mutating(args: dict[str, Any], _ctx: dict[str, Any]) -> bool:
    action = str(args.get("action") or "").strip().lower()
    label = str(args.get("name") or args.get("target") or "").strip()
    from hark.core import policy as policy_mod

    if action in ("click", "double_click", "right_click"):
        has_point = isinstance(args.get("x"), (int, float)) and isinstance(args.get("y"), (int, float))
        if not label and has_point:
            return True
        return bool(policy_mod.classify_desktop_action(action, label)["mutating"])
    if action == "hotkey":
        keys = str(args.get("keys") or args.get("target") or "").lower()
        if policy_mod.classify_desktop_action("hotkey", keys)["mutating"] or any(
                k in keys for k in ("enter", "return", "f4", "delete")):
            return True
        return False
    if action == "drag":
        return True
    return False


def v3_act(
    args: dict[str, Any],
    context: Optional[dict[str, Any]] = None,
    *,
    desktop_open_fn: Callable[[dict[str, Any], Optional[dict[str, Any]]], dict[str, Any]],
    desktop_click_fn: Callable[[dict[str, Any], Optional[dict[str, Any]]], dict[str, Any]],
    media_control_fn: Callable[[dict[str, Any], Optional[dict[str, Any]]], dict[str, Any]],
    mouse_guard: Any,
    emit_progress_fn: Optional[Callable[..., None]] = None,
) -> dict[str, Any]:
    """Canonical v3 desktop action tool: open, focus, click, double_click, right_click, drag, scroll, type, hotkey, media."""
    from hark.tools import desktop as desk_mod

    emit = emit_progress_fn if callable(emit_progress_fn) else _noop_emit
    action = str(args.get("action") or "").strip().lower()
    emit("act", f"act.{action}", str(args.get("target") or args.get("name") or args.get("keys") or "")[:80], pct=35)

    if action == "open":
        if str(args.get("kind") or "").strip().lower() == "music":
            from hark.tools import browser as web
            res = web.SESSION.media_tab("search_in_tab", query=str(args.get("target") or ""), site=str(args.get("site") or "youtube"))
        else:
            res = desktop_open_fn(args, context)
    elif action == "media":
        res = media_control_fn(
            {"action": args.get("media_action") or args.get("command") or args.get("target") or "",
             "steps": args.get("steps", 1)},
            context,
        )
    elif action == "focus":
        query = str(args.get("target") or args.get("title") or args.get("name") or "").strip()
        if not query:
            return {"error": "focus needs target=<part of the window title>. "
                             "Call screen(action='list_windows') to list open windows, then pass the title."}
        res = desk_mod.focus_window(query)
    elif action in ("click", "double_click", "right_click"):
        x, y = args.get("x"), args.get("y")
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            btn = "right" if action == "right_click" else "left"
            clicks = 2 if action == "double_click" else 1
            mouse_guard.resume()
            res = desk_mod.desktop_click_point(int(x), int(y), button=btn, clicks=clicks, guard=mouse_guard)
        else:
            res = desktop_click_fn(args, context)
    elif action == "drag":
        try:
            mouse_guard.resume()
            res = desk_mod.desktop_drag(
                int(args["x1"]), int(args["y1"]), int(args["x2"]), int(args["y2"]),
                guard=mouse_guard,
            )
        except (KeyError, TypeError, ValueError):
            res = {"error": "drag requires integer x1, y1, x2, y2."}
    elif action == "scroll":
        x = int(args["x"]) if isinstance(args.get("x"), (int, float)) else None
        y = int(args["y"]) if isinstance(args.get("y"), (int, float)) else None
        try:
            amount = int(float(args.get("amount") or 3))
        except (TypeError, ValueError):
            return {"error": "scroll amount must be a number of wheel steps, for example 3."}
        res = desk_mod.desktop_scroll(
            direction=str(args.get("direction") or "down"),
            amount=amount,
            x=x, y=y,
        )
    elif action == "type":
        res = desk_mod.desktop_type(str(args.get("text") or ""))
    elif action == "hotkey":
        res = desk_mod.desktop_hotkey(str(args.get("keys") or args.get("target") or ""))
    else:
        return {"error": "act action must be open, focus, click, double_click, right_click, drag, scroll, type, hotkey, or media."}

    emit("act", f"act.{action}", "done", pct=100, status="error" if "error" in res else "done")
    return res


def v3_screen(
    args: dict[str, Any],
    context: Optional[dict[str, Any]] = None,
    *,
    desktop_context_fn: Callable[[dict[str, Any], Optional[dict[str, Any]]], dict[str, Any]],
    read_clipboard_fn: Callable[[dict[str, Any], Optional[dict[str, Any]]], dict[str, Any]],
    core_resolver: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    """Canonical v3 sensing tool: window, list_windows, ui, clipboard, time, capture."""
    from hark.tools import desktop as desk_mod, vision as vis_mod

    action = str(args.get("action") or "window").strip().lower()
    if action == "window":
        info = vis_mod.get_active_window_info()
        return {"status": "ok", "window": info.get("title") or "(none)", **info}
    if action in ("list_windows", "windows"):
        return {"status": "ok", **desk_mod.list_windows(include_empty=bool(args.get("include_empty", False)))}
    if action == "ui":
        return desktop_context_fn({"what": "ui", "limit": args.get("limit", 40)}, context)
    if action == "clipboard":
        return read_clipboard_fn({}, context)
    if action == "time":
        return desktop_context_fn({"what": "time"}, context)
    if action == "capture":
        core = _resolve_core(core_resolver)
        settings = core.load_settings() if core is not None else {}
        mode = str(args.get("mode") or settings.get("vision_crop") or "window")
        return core.capture_screen(mode=mode) if core is not None else {"error": "core unavailable"}
    return {"error": "screen action must be window, list_windows, ui, clipboard, time, or capture."}


def v3_mission(
    args: dict[str, Any],
    _context: Optional[dict[str, Any]] = None,
    *,
    core_resolver: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    """Canonical v3 autonomous mission tool: start, status, steer, cancel, rollback."""
    core = _resolve_core(core_resolver)
    if core is None:
        return {"error": "core unavailable"}
    action = str(args.get("action") or "status").strip().lower()
    mid = str(args.get("mission_id") or "").strip()
    if action == "start":
        goal = str(args.get("goal") or "").strip()
        if not goal:
            return {"error": "goal is required to start a mission."}
        max_steps = max(1, min(int(args.get("max_steps") or 20), 50))
        agent_id = str(args.get("agent_id") or "").strip() or None
        try:
            new_id = core.start_mission(goal, max_steps=max_steps, agent_id=agent_id)
        except ValueError as exc:
            return {"error": str(exc)}
        rec = core.MISSION_RUNNER.get_mission(new_id)
        return {"status": "started", "mission_id": new_id, "mission": rec.to_dict() if rec else {"id": new_id}}
    if action == "status":
        if mid:
            rec = core.MISSION_RUNNER.get_mission(mid)
            return rec.to_dict() if rec else {"error": f"Unknown mission '{mid}'."}
        return {"status": "ok", "missions": core.MISSION_RUNNER.list_missions()}
    if action == "steer":
        instruction = str(args.get("instruction") or "").strip()
        if not mid or not instruction:
            return {"error": "mission_id and instruction are required to steer."}
        ok = core.MISSION_RUNNER.steer(mid, instruction)
        return {"status": "steered" if ok else "not_running", "ok": ok, "mission_id": mid}
    if action == "cancel":
        if not mid:
            return {"error": "mission_id is required to cancel."}
        ok = core.MISSION_RUNNER.cancel(mid)
        return {"status": "cancelled" if ok else "not_running", "ok": ok, "mission_id": mid}
    if action == "rollback":
        if not mid:
            return {"error": "mission_id is required to rollback."}
        return core.MISSION_RUNNER.rollback(mid)
    return {"error": "mission action must be start, status, steer, cancel, or rollback."}
