"""Unified declarative ToolSpec and ToolPipeline middleware for hark v3.

Execution order in ToolPipeline.execute():
  Enabled Check -> Secret Guard -> Approval Gate (mode: confirm parks mutating
  actions in ApprovalQueue; yolo runs everything) -> ProgressBus Emit (start)
  -> Handler -> Optional Verify-After-Act -> Optional Trimtok Fold (fail-open)
  -> ProgressBus Emit (done/error) + Incident Callback.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
import sys
import threading
import time
import uuid
from typing import Any, Callable, Optional, Union

from hark.core.policy import secret_block_reason as _policy_secret_reason

MutatingResolver = Union[bool, Callable[[dict[str, Any], dict[str, Any]], bool]]
ToolHandler = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
VerifyHook = Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Optional[dict[str, Any]]]
IncidentHook = Callable[[str, str, dict[str, Any], dict[str, Any]], None]


def noop_emit(*_args: Any, **_kwargs: Any) -> None:
    """Shared no-op progress emitter for dispatchers without a progress bus."""
    return None


def core_from_resolver(core_resolver: Any = None) -> Any:
    """Resolve the live hark_core module without importing hark_tools."""
    if core_resolver is not None:
        return core_resolver()
    return sys.modules.get("hark_core")


def validate_http_url_fallback(raw: str) -> str:
    from hark.tools.browser import normalize_http_url
    clean, err = normalize_http_url(raw)
    if err or not clean:
        raise ValueError(f"Only http:// and https:// web URLs are allowed ({err or 'invalid url'}).")
    return clean

_PATH_KEYS = frozenset({"path", "root", "file", "target", "source", "dest", "dst", "src", "cwd", "command", "cmd"})


def _policy_secret_check(value: str) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    reason = _policy_secret_reason(text)
    return str(reason) if reason else None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    handler: ToolHandler
    label: str
    properties: dict[str, Any] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    mutating: MutatingResolver = False
    validate: Optional[Callable[[dict[str, Any], dict[str, Any]], Optional[dict[str, Any]]]] = None
    progress_label: str = ""
    setting: Optional[str] = None
    default_enabled: bool = True
    posix_only: bool = False
    delegate_gate: bool = False
    async_reply: bool = False
    where: str = "server"
    verify: Optional[VerifyHook] = None
    trimtok_kind: Optional[str] = None
    routing_hint: str = ""
    group: str = "general"
    catalog_visible: bool = True

    def declaration(self) -> dict[str, Any]:
        decl: dict[str, Any] = {"name": self.name, "description": self.description}
        if self.properties:
            decl["parameters"] = {"type": "OBJECT", "properties": self.properties}
            if self.required:
                decl["parameters"]["required"] = list(self.required)
        return decl

    def is_enabled(self, settings: dict[str, Any]) -> bool:
        if self.posix_only and os.name != "posix":
            return False
        return True if self.setting is None else bool(settings.get(self.setting, self.default_enabled))

    def resolve_mutating(self, args: dict[str, Any], ctx: dict[str, Any]) -> bool:
        raw = self.mutating(args, ctx) if callable(self.mutating) else self.mutating
        return bool(raw)


class ToolRegistry:
    """Container of declarative ToolSpecs."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        self._specs[spec.name] = spec
        return spec

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._specs.get(name)

    def names(self) -> list[str]:
        return list(self._specs.keys())

    def list_specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def catalog(self, settings: Optional[dict[str, Any]] = None, *, include_hidden: bool = False) -> list[dict[str, Any]]:
        cfg = settings if settings is not None else {}
        return [
            s.declaration() for s in self._specs.values()
            if (include_hidden or s.catalog_visible) and s.is_enabled(cfg)
        ]

    def disabled_tools(self, settings: Optional[dict[str, Any]] = None) -> list[tuple[str, str]]:
        cfg = settings if settings is not None else {}
        out: list[tuple[str, str]] = []
        for s in self._specs.values():
            if s.catalog_visible and s.setting and not s.is_enabled(cfg):
                out.append((s.name, s.setting))
        return out


def _scan_value_for_secrets(val: Any, key: str, checker: Callable[[str], Optional[str]]) -> Optional[str]:
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        if key.lower() in ("params", "arguments") and s.startswith("{") and s.endswith("}"):
            try:
                import json as _json
                parsed = _json.loads(s)
                if isinstance(parsed, dict):
                    return _scan_args_for_secrets(parsed, checker)
            except ValueError:
                pass
        if (
            key.lower() in _PATH_KEYS
            or "\\" in s
            or "/" in s
            or ".env" in s.lower()
            or s.lower().endswith((".pem", ".key", ".p12", ".pfx", "keys.json", "id_rsa", "id_ed25519"))
        ):
            if reason := checker(s):
                return str(reason) if isinstance(reason, str) else "Secret path is blocked."
        return None
    if isinstance(val, dict):
        return _scan_args_for_secrets(val, checker)
    if isinstance(val, list):
        for item in val:
            if reason := _scan_value_for_secrets(item, key, checker):
                return reason
    return None


def _scan_args_for_secrets(args: dict[str, Any], checker: Callable[[str], Optional[str]]) -> Optional[str]:
    for key, val in args.items():
        if reason := _scan_value_for_secrets(val, str(key), checker):
            return reason
    return None


def _emit(bus: Any, kind: str, step: str, detail: str, *, status: str = "working",
          pct: Optional[int] = None, meta: Optional[dict[str, Any]] = None) -> None:
    emit_fn = getattr(bus, "emit", None) if bus is not None else None
    if not callable(emit_fn):
        return
    try:
        emit_fn(kind, step, detail, pct=pct, status=status, meta=meta)
    except Exception:
        pass


def derive_scope_key(tool_name: str, args: dict[str, Any]) -> str:
    """Derive a stable call-scoped permission key for mutating approvals (zero subprocess spawns)."""
    name = str(tool_name or "").strip().lower()
    a = args if isinstance(args, dict) else {}
    if name == "files":
        raw = str(a.get("path") or "").replace("\\", "/").strip()
        action = str(a.get("action") or "write").lower()
        if not raw:
            return f"files:{action}:workspace"
        parts = [p for p in raw.split("/") if p and not re.fullmatch(r"[A-Za-z]:", p)]
        folder = "/".join(parts[:-1]) or "_root_"
        return f"files:{action}:{folder[-80:]}"
    if name == "browser":
        url = str(a.get("url") or "").strip()
        if not url:
            try:
                from hark.tools import browser as web
                cur_fn = getattr(web.SESSION, "current_url", None)
                if callable(cur_fn):
                    url = str(cur_fn() or "").strip()
                if not url:
                    pg = getattr(web.SESSION, "page", None) or getattr(web.SESSION, "_page", None)
                    if pg is not None:
                        url = str(getattr(pg, "url", "") or "").strip()
                if not url:
                    url = str(getattr(web.SESSION, "_snapshot_url", "") or "").strip()
            except Exception:
                url = ""
        if "://" not in url:
            return ""
        domain = url.split("://", 1)[-1].split("/", 1)[0].lower()
        return f"browser:interact:{domain}" if domain else ""
    if name == "forge":
        act = str(a.get("action") or "").strip().lower()
        iid = str(a.get("id") or "").strip().lower()
        if act == "run" and iid:
            return f"forge:run:{iid}"
        return ""
    if name == "shell":
        return "shell:workspace"
    return f"{name}:mutating"


def _default_summary(spec: Any, args: dict[str, Any]) -> str:
    name = str(getattr(spec, "name", "") or "")
    if name == "shell":
        cmd = " ".join(str(args.get("command") or "").split())[:120]
        if cmd:
            return f"Run: {cmd}"
    if name == "files":
        act = str(args.get("action") or "").strip().lower()
        path = str(args.get("path") or "").strip()
        if act and path:
            return f"{act.capitalize()} {path}"[:140]
    if name == "browser":
        target = str(args.get("url") or args.get("ref") or args.get("tab") or "").strip()
        if target:
            return f"Browser {str(args.get('action') or 'open')}: {target}"[:140]
    return f"{getattr(spec, 'progress_label', '') or getattr(spec, 'label', '')} ({name})"


def _default_detail(spec: Any, args: dict[str, Any]) -> str:
    """Approval detail for the pre-handler park: enough for the user to judge the change."""
    name = str(getattr(spec, "name", "") or "")
    if name == "files":
        act = str(args.get("action") or "").strip().lower()
        path = str(args.get("path") or "").strip()
        old = str(args.get("old") or "")
        new = str(args.get("new") or "")
        parts = [f"{act} {path}".strip()]
        if old:
            parts.append(f"- {old[:400]}")
        if new:
            parts.append(f"+ {new[:400]}")
        edits = args.get("edits")
        if isinstance(edits, list) and edits:
            for e in edits[:5]:
                if isinstance(e, dict):
                    if e.get("old"):
                        parts.append(f"- {str(e.get('old'))[:200]}")
                    if e.get("new"):
                        parts.append(f"+ {str(e.get('new'))[:200]}")
        return "\n".join(p for p in parts if p)[:1200]
    if name == "shell":
        cmd = " ".join(str(args.get("command") or "").split())[:400]
        if cmd:
            return f"Run: {cmd}"
    return f"Mutating action requested for {name} (confirm mode)"


def _propose(queue: Any, spec: ToolSpec, args: dict[str, Any], mutating: bool = True,
             retry: Optional[Callable[[Any, bool], Any]] = None,
             summary: str = "", detail: str = "") -> dict[str, Any]:
    summary = summary or _default_summary(spec, args)
    detail = detail or _default_detail(spec, args)
    scope_key = derive_scope_key(spec.name, args)
    payload = {"tool": spec.name, "args": dict(args), "scope_key": scope_key}
    if queue is not None and callable(getattr(queue, "propose", None)):
        item = queue.propose(action=spec.name, summary=summary, detail=detail, mutating=mutating,
                             payload=payload, callback=retry)
        approval_id = str(item.get("id", "")) if isinstance(item, dict) else str(getattr(item, "id", ""))
    else:
        approval_id = f"apr_{uuid.uuid4().hex[:10]}"
    return {
        "status": "needs_approval", "approval_id": approval_id, "action": spec.name,
        "summary": summary, "detail": detail, "mutating": bool(mutating),
        "scope_key": scope_key,
    }


def _fold_trimtok(bridge: Any, result: dict[str, Any], kind: str) -> dict[str, Any]:
    compress_fn = getattr(bridge, "compress_output", None) if bridge is not None else None
    if not callable(compress_fn) or not isinstance(result, dict):
        return result
    updated = dict(result)
    for key in ("output", "stdout", "text"):
        val = updated.get(key)
        if isinstance(val, str) and val:
            try:
                folded = compress_fn(val, kind=kind)
                if isinstance(folded, dict) and isinstance(folded.get("text"), str):
                    updated[key] = folded["text"]
                    if folded.get("compressed"):
                        updated["_trimtok_folded"] = True
                elif isinstance(folded, str) and folded:
                    updated[key] = folded
            except Exception:
                pass  # strict fail-open
    return updated


class ToolPipeline:
    """Middleware runner for registered tools."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        settings_provider: Union[dict[str, Any], Callable[[], dict[str, Any]], None] = None,
        approval_queue: Any = None,
        scope_store: Any = None,
        progress_bus: Any = None,
        trimtok_bridge: Any = None,
        incident_callback: Optional[IncidentHook] = None,
        secret_checker: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        self.registry = registry
        self._settings_provider = settings_provider
        self.approval_queue = approval_queue
        self.scope_store = scope_store
        self.progress_bus = progress_bus
        self.trimtok_bridge = trimtok_bridge
        self.incident_callback = incident_callback
        self._secret_checker = secret_checker or _policy_secret_check

    def _scope_allows(self, scope_key: str, mutating: bool = True) -> bool:
        if self.scope_store is None:
            return False
        fn = getattr(self.scope_store, "is_allowed", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(scope_key, mutating))
        except Exception:
            return False

    def _load_settings(self, ctx: dict[str, Any]) -> dict[str, Any]:
        if isinstance(ctx.get("settings"), dict):
            return ctx["settings"]
        if callable(self._settings_provider):
            try:
                res = self._settings_provider()
                return res if isinstance(res, dict) else {}
            except Exception:
                return {}
        return self._settings_provider if isinstance(self._settings_provider, dict) else {}

    def _notify_incident(self, tool_name: str, error: str, args: dict[str, Any], ctx: dict[str, Any]) -> None:
        if self.incident_callback is not None:
            try:
                self.incident_callback(tool_name, error, args, ctx)
            except Exception:
                pass

    def execute(
        self,
        name: str,
        args: Optional[dict[str, Any]] = None,
        ctx: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        call_args = dict(args or {})
        call_ctx = dict(ctx or {})
        spec = self.registry.get(name)
        if spec is None:
            err = f"Unknown tool: {name}"
            self._notify_incident(name, err, call_args, call_ctx)
            return {"error": err, "code": "unknown_tool"}

        if not spec.delegate_gate and not spec.is_enabled(self._load_settings(call_ctx)):
            return {"error": f"Tool '{spec.name}' is disabled ({spec.setting}).", "code": "disabled", "tool": spec.name}

        if secret_reason := _scan_args_for_secrets(call_args, self._secret_checker):
            self._notify_incident(spec.name, secret_reason, call_args, call_ctx)
            return {"error": secret_reason, "code": "secret_blocked", "tool": spec.name}

        missing = [key for key in spec.required if call_args.get(key) in (None, "")]
        if missing:
            err = f"{spec.name} requires: {', '.join(missing)}."
            self._notify_incident(spec.name, err, call_args, call_ctx)
            return {"error": err, "code": "missing_arg", "tool": spec.name}

        mutating = spec.resolve_mutating(call_args, call_ctx)
        if spec.validate is not None:
            try:
                verr = spec.validate(call_args, call_ctx)
            except Exception as exc:
                verr = {"error": f"{spec.name} validation failed: {type(exc).__name__}", "code": "invalid_arg", "tool": spec.name}
            if isinstance(verr, dict) and verr.get("error"):
                self._notify_incident(spec.name, str(verr["error"]), call_args, call_ctx)
                return verr
        approval_mode = str(self._load_settings(call_ctx).get("approval_mode") or "confirm").strip().lower()
        if approval_mode not in ("confirm", "yolo"):
            approval_mode = "confirm"
        ctx_override = str(call_ctx.get("approval_mode") or "").strip().lower()
        if ctx_override in ("confirm", "yolo"):
            approval_mode = ctx_override
        if approval_mode == "yolo" and mutating:
            approved = True
            call_ctx["approved"] = True
            call_ctx["approval_source"] = "auto_yolo"
            source = "auto_yolo"
        else:
            approved = bool(call_ctx.get("approved"))
            source = str(call_ctx.get("approval_source") or ("ui_click" if approved else approval_mode))
        scope_key = derive_scope_key(spec.name, call_args)
        if mutating and not approved and self._scope_allows(scope_key, mutating):
            approved = True
            source = "scope_grant"
            call_ctx["approved"] = True
            call_ctx["approval_source"] = source
        if mutating and not approved:
            if call_ctx.get("mission"):
                return {"status": "needs_approval", "mutating": True, "approval_mode": approval_mode,
                        "summary": f"{spec.progress_label or spec.label} ({spec.name})",
                        "detail": f"Mutating action requested for {spec.name}"}
            retry = lambda item, ok: ok and self.execute(                                              
                spec.name, args, {**call_ctx, "approved": True, "approval_source": getattr(item, "decision_source", None) or "ui_click"})
            parked = _propose(self.approval_queue, spec, call_args, mutating, retry)
            parked["approval_mode"] = approval_mode
            _emit(self.progress_bus, "approval", spec.progress_label or spec.label,
                  "Waiting for approval (confirm mode)", status="waiting_approval",
                  meta={"tool": spec.name, "mutating": True, "approval_mode": approval_mode})
            return parked

        step = spec.progress_label or spec.label
        t0 = time.monotonic()
        _emit(self.progress_bus, "tool", step, f"Running {spec.name}", status="working", pct=0,
              meta={"tool": spec.name, "mutating": mutating})

        try:
            result = spec.handler(call_args, call_ctx)
            if not isinstance(result, dict):
                result = {"result": result}
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            _emit(self.progress_bus, "tool", step, err, status="error", meta={"tool": spec.name, "mutating": mutating})
            self._notify_incident(spec.name, err, call_args, call_ctx)
            return {"error": err, "code": "handler_exception", "tool": spec.name}

        if result.get("status") == "needs_approval" and not approved:
            handler_mutating = mutating
            carry = dict(result.get("approval_ctx") or {})
            if handler_mutating and self._scope_allows(scope_key, handler_mutating):
                return self.execute(
                    spec.name, call_args,
                    {**call_ctx, "approved": True, "approval_source": "scope_grant", **carry},
                )
            if call_ctx.get("mission"):
                return result

            def retry_handler(item: Any, ok: bool, _carry: dict[str, Any] = carry) -> Any:
                if not ok:
                    return None
                return self.execute(spec.name, call_args,
                                    {**call_ctx, "approved": True, "approval_source": getattr(item, "decision_source", None) or "ui_click", **_carry})

            parked = _propose(self.approval_queue, spec, call_args, handler_mutating, retry_handler,
                              summary=str(result.get("summary") or ""),
                              detail=str(result.get("detail") or result.get("diff") or ""))
            parked["approval_mode"] = approval_mode
            _emit(self.progress_bus, "approval", spec.progress_label or spec.label,
                  "Waiting for approval (confirm mode)", status="waiting_approval",
                  meta={"tool": spec.name, "mutating": handler_mutating, "approval_mode": approval_mode})
            return parked

        verify_hook = spec.verify or call_ctx.get("verify_after_act")
        if callable(verify_hook) and not result.get("error"):
            try:
                if (vres := verify_hook(call_args, result, call_ctx)) is not None:
                    result = {**result, "verification": vres}
                    # A failed postcondition is a failed tool call, not a successful
                    if isinstance(vres, dict) and vres.get("ok") is False and not result.get("error"):
                        result["error"] = str(vres.get("error") or "Post-action verification failed.")
                        result["code"] = "verification_failed"
            except Exception as exc:
                verify_error = f"Verification failed: {type(exc).__name__}: {exc}"
                result = {**result, "verification": {"ok": False, "error": str(exc)}}
                if not result.get("error"):
                    result["error"] = verify_error
                    result["code"] = "verification_failed"

        tk_kind = spec.trimtok_kind or call_ctx.get("trimtok_kind")
        if tk_kind and self.trimtok_bridge is not None:
            result = _fold_trimtok(self.trimtok_bridge, result, str(tk_kind))

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        verification = result.get("verification")
        verification_failed = isinstance(verification, dict) and verification.get("ok") is False
        if result.get("error") or result.get("ok") is False or verification_failed:
            err_msg = str(result.get("error") or (
                verification.get("error") if verification_failed else ""
            ) or "tool returned ok=False")
            _emit(self.progress_bus, "tool", step, err_msg[:200], status="error",
                  meta={"tool": spec.name, "mutating": mutating, "elapsed_ms": elapsed_ms})
            self._notify_incident(spec.name, err_msg, call_args, call_ctx)
        else:
            _emit(self.progress_bus, "tool", step, f"Finished {spec.name}", status="done", pct=100,
                  meta={"tool": spec.name, "mutating": mutating, "elapsed_ms": elapsed_ms})
        return result
