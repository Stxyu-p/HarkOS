"""Global Hotkey settings & live rebinding domain router."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from hark.http import HttpError, Router
from hark.tools.hotkey import parse_hotkey

_HOTKEY_SETTING_MAP: dict[str, str] = {
    "toggle_call": "hotkey_call",
    "toggle_mute": "hotkey_mute",
    "toggle_dictate": "hotkey_dictate",
    "toggle_translate": "hotkey_translate",
    "toggle_orb": "hotkey_orb",
    "point_ask": "hotkey_point_ask",
}
_SETTING_TO_CMD: dict[str, str] = {v: k for k, v in _HOTKEY_SETTING_MAP.items()}
_HOTKEY_REBIND_HOOK: Optional[Callable[[bool, dict[str, str]], dict[str, Any]]] = None
_HOTKEY_STATUS_HOOK: Optional[Callable[[], dict[str, Any]]] = None


def register_hotkey_hooks(
    core_fn: Callable[[], Any],
    *,
    rebind_fn: Optional[Callable[[bool, dict[str, str]], dict[str, Any]]] = None,
    status_fn: Optional[Callable[[], dict[str, Any]]] = None,
) -> None:
    """Attach live hotkey rebind/status callbacks from the standalone server."""
    global _HOTKEY_REBIND_HOOK, _HOTKEY_STATUS_HOOK
    _HOTKEY_REBIND_HOOK = rebind_fn
    _HOTKEY_STATUS_HOOK = status_fn
    try:
        core = core_fn()
        core._HOTKEY_HOOKS = {"rebind": rebind_fn, "status": status_fn}
    except Exception:
        pass


def _get_hotkey_hooks(core: Any) -> tuple[Optional[Callable], Optional[Callable]]:
    shared = getattr(core, "_HOTKEY_HOOKS", None) or {}
    rebind_fn = _HOTKEY_REBIND_HOOK or shared.get("rebind")
    status_fn = _HOTKEY_STATUS_HOOK or shared.get("status")
    return rebind_fn, status_fn


def _bindings_from_settings(settings: dict[str, Any]) -> dict[str, str]:
    return {cmd: str(settings.get(skey) or "").strip() for cmd, skey in _HOTKEY_SETTING_MAP.items()}


def _validate_bindings_offline(bindings: dict[str, str]) -> dict[str, str]:
    failed: dict[str, str] = {}
    for cmd, spec in bindings.items():
        if not spec:
            continue
        try:
            parse_hotkey(spec)
        except ValueError as exc:
            failed[cmd] = str(exc)
    return failed


def _apply_live_hotkeys(core: Any, settings: dict[str, Any]) -> dict[str, Any]:
    enabled = bool(settings.get("hotkeys_enabled", True))
    bindings = _bindings_from_settings(settings)
    rebind_fn, _ = _get_hotkey_hooks(core)
    if rebind_fn is not None:
        res = rebind_fn(enabled, bindings) or {}
        return {
            "enabled": enabled,
            "bindings": bindings,
            "registered": dict(res.get("registered") or {}),
            "failed": dict(res.get("failed") or {}),
        }
    failed = _validate_bindings_offline(bindings) if enabled else {}
    return {"enabled": enabled, "bindings": bindings, "registered": {}, "failed": failed}


def _hotkeys_status_sync(core: Any) -> dict[str, Any]:
    settings = core.load_settings()
    enabled = bool(settings.get("hotkeys_enabled", True))
    bindings = _bindings_from_settings(settings)
    _, status_fn = _get_hotkey_hooks(core)
    if status_fn is not None:
        live = status_fn() or {}
        return {
            "ok": True,
            "enabled": enabled,
            "bindings": bindings,
            "registered": dict(live.get("registered") or {}),
            "failed": dict(live.get("failed") or {}),
        }
    return {
        "ok": True,
        "enabled": enabled,
        "bindings": bindings,
        "registered": {},
        "failed": _validate_bindings_offline(bindings) if enabled else {},
    }


def _post_hotkeys_sync(core: Any, body: dict[str, Any]) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    if "enabled" in body:
        patch["hotkeys_enabled"] = bool(body["enabled"])
    raw_bindings = body.get("bindings")
    if raw_bindings is not None:
        if not isinstance(raw_bindings, dict):
            raise ValueError("bindings must be an object")
        for key, val in raw_bindings.items():
            cmd = _SETTING_TO_CMD.get(str(key), str(key))
            if cmd not in _HOTKEY_SETTING_MAP:
                raise ValueError(f"Unknown hotkey command '{key}'")
            patch[_HOTKEY_SETTING_MAP[cmd]] = str(val or "").strip().lower()
    settings = core.save_settings(patch) if patch else core.load_settings()
    live = _apply_live_hotkeys(core, settings)
    return {"ok": True, **live}


def build_hotkeys_router(core_fn: Callable[[], Any]) -> Router:
    """Register `/hotkeys` GET and POST endpoints on a standalone Router."""
    r = Router()

    @r.get("/hotkeys")
    async def get_hotkeys() -> dict[str, Any]:
        """Return configured global hotkeys and live Active vs Conflict status."""
        return await asyncio.to_thread(_hotkeys_status_sync, core_fn())

    @r.post("/hotkeys")
    async def post_hotkeys(body: dict[str, Any]) -> dict[str, Any]:
        """Save global hotkey settings and live-rebind without restarting the server."""
        body = body if isinstance(body, dict) else {}
        try:
            return await asyncio.to_thread(_post_hotkeys_sync, core_fn(), body)
        except ValueError as exc:
            raise HttpError(400, str(exc)) from None

    return r
