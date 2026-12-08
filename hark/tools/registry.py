"""Unified declarative ToolSpec and ToolPipeline middleware for hark v3.

Execution order in ToolPipeline.execute():
  Enabled Check -> Secret Guard -> Tier Check (parks Tier 2/3/4 in ApprovalQueue;
  Tier 4 click_only!) -> ProgressBus Emit (start) -> Handler -> Optional Verify-After-Act
  -> Optional Trimtok Fold (fail-open) -> ProgressBus Emit (done/error) + Incident Callback.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
import uuid
from typing import Any, Callable, Optional, Union

TierResolver = Union[int, Callable[[dict[str, Any], dict[str, Any]], int]]
ToolHandler = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
VerifyHook = Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Optional[dict[str, Any]]]
IncidentHook = Callable[[str, str, dict[str, Any], dict[str, Any]], None]

_FALLBACK_SECRET_RE = re.compile(
    r"(^|[\\/])(\.env(\.[^\\/]*)?|\.ssh|\.gnupg|\.aws|keys\.json|login\s+data|"
    r"cookies(\.sqlite)?|.*\.(pem|key|pfx|p12)|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|"
    r".*(secret|credential).*)($|[\\/])",
    re.IGNORECASE,
)
_PATH_KEYS = frozenset({"path", "root", "file", "target", "source", "dest", "dst", "src", "cwd", "command", "cmd"})


def _policy_secret_check(value: str) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        from hark.core import policy as _policy  # type: ignore[import-not-found]
        reason_fn = getattr(_policy, "secret_block_reason", None)
        if callable(reason_fn):
            res = reason_fn(text)
            if res:
                return str(res)
        elif callable(getattr(_policy, "is_secret_path", None)) and _policy.is_secret_path(text):
            return f"Blocked by secret guard: {text}"
    except Exception:
        pass
    if _FALLBACK_SECRET_RE.search(text):
        return f"Blocked by hard secret guard: {text}"
    return None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    handler: ToolHandler
    label: str
    properties: dict[str, Any] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    tier: TierResolver = 0
    progress_label: str = ""
    setting: Optional[str] = None
    default_enabled: bool = True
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
        return True if self.setting is None else bool(settings.get(self.setting, self.default_enabled))

    def resolve_tier(self, args: dict[str, Any], ctx: dict[str, Any]) -> int:
        raw = self.tier(args, ctx) if callable(self.tier) else self.tier
        return max(0, min(4, int(raw)))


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
        # Decode JSON object strings (e.g. forge.params / local_mcp.arguments) before secret scanning.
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
    """Derive a stable call-scoped permission key for Tier 2-3 approvals (zero subprocess spawns)."""
    name = str(tool_name or "").strip().lower()
    a = args if isinstance(args, dict) else {}
    if name == "files":
        raw = str(a.get("path") or "").replace("\\", "/").strip()
        action = str(a.get("action") or "write").lower()
        if not raw:
            return f"files:{action}:workspace"
        parts = [p for p in raw.split("/") if p and not re.fullmatch(r"[A-Za-z]:", p)]
        # Scope to the file's own folder: one grant must never cover a whole drive.
        folder = "/".join(parts[:-1]) or "_root_"
        return f"files:{action}:{folder[-80:]}"
    if name == "browser":
        url = str(a.get("url") or "").strip()
        if not url:
            try:
                from hark.tools.bsk_driver import BSK_DRIVER
                url = str(getattr(BSK_DRIVER, "active_tab_url", "") or "").strip()
            except Exception:
                url = ""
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
    return f"{name}:tier2"


def _default_summary(spec: Any, args: dict[str, Any]) -> str:
    """What the user is actually approving: the command or the path, not the tool's name."""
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


def _propose(queue: Any, spec: ToolSpec, args: dict[str, Any], tier: int,
             retry: Optional[Callable[[Any, bool], Any]] = None,
             summary: str = "", detail: str = "") -> dict[str, Any]:
    summary = summary or _default_summary(spec, args)
    detail = detail or f"Tier {tier} action requested for {spec.name}"
    scope_key = derive_scope_key(spec.name, args)
    payload = {"tool": spec.name, "args": dict(args), "scope_key": scope_key}
    if queue is not None and callable(getattr(queue, "propose", None)):
        item = queue.propose(action=spec.name, summary=summary, detail=detail, tier=tier,
                             payload=payload, callback=retry)
        approval_id = str(item.get("id", "")) if isinstance(item, dict) else str(getattr(item, "id", ""))
        click_only = bool(item.get("click_only", tier >= 4)) if isinstance(item, dict) else bool(getattr(item, "click_only", tier >= 4))
    else:
        approval_id = f"apr_{uuid.uuid4().hex[:10]}"
        click_only = tier >= 4
    return {
        "status": "needs_approval", "approval_id": approval_id, "action": spec.name,
        "summary": summary, "detail": detail, "tier": tier, "click_only": click_only,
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

    def _scope_allows(self, scope_key: str, tier: int) -> bool:
        if tier >= 4 or self.scope_store is None:
            return False
        fn = getattr(self.scope_store, "is_allowed", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(scope_key, tier))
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

        # 1. Enabled Check
        if not spec.is_enabled(self._load_settings(call_ctx)):
            return {"error": f"Tool '{spec.name}' is disabled ({spec.setting}).", "code": "disabled", "tool": spec.name}

        # 2. Secret Guard
        if secret_reason := _scan_args_for_secrets(call_args, self._secret_checker):
            self._notify_incident(spec.name, secret_reason, call_args, call_ctx)
            return {"error": secret_reason, "code": "secret_blocked", "tool": spec.name}

        # 3. Tier Check (parks Tier 2/3/4; Tier 4 requires UI click_only)
        tier = spec.resolve_tier(call_args, call_ctx)
        # Approval is trusted context supplied by the host/ApprovalQueue only.
        # Never accept a model-controlled tool argument as authorization.
        approved = bool(call_ctx.get("approved"))
        source = str(call_ctx.get("approval_source") or ("ui_click" if approved else "unknown"))
        scope_key = derive_scope_key(spec.name, call_args)
        if not approved and 2 <= tier < 4 and self._scope_allows(scope_key, tier):
            approved = True
            source = "scope_grant"
            call_ctx["approved"] = True
            call_ctx["approval_source"] = source
        if tier >= 4 and approved and source != "ui_click":
            err = "Tier 4 approvals require explicit UI click; voice approval is forbidden."
            self._notify_incident(spec.name, err, call_args, call_ctx)
            return {"error": err, "code": "click_only_required", "tier": tier, "click_only": True, "tool": spec.name}
        if tier >= 2 and not approved:
            if call_ctx.get("mission"):
                # MissionRunner parks its own approval (it needs mission_id) and re-runs the
                # tool itself; a callback here would execute the same action twice.
                return {"status": "needs_approval", "tier": tier, "click_only": tier >= 4,
                        "summary": f"{spec.progress_label or spec.label} ({spec.name})",
                        "detail": f"Tier {tier} action requested for {spec.name}"}
            retry = lambda item, ok: ok and self.execute(  # noqa: E731 - one closure, no helper needed
                spec.name, args, {**call_ctx, "approved": True, "approval_source": getattr(item, "decision_source", None) or "ui_click"})
            parked = _propose(self.approval_queue, spec, call_args, tier, retry)
            _emit(self.progress_bus, "approval", spec.progress_label or spec.label,
                  f"Waiting for Tier {tier} approval", status="waiting_approval",
                  meta={"tool": spec.name, "tier": tier, "click_only": parked["click_only"]})
            return parked

        # 4. ProgressBus Emit (start)
        step = spec.progress_label or spec.label
        t0 = time.monotonic()
        _emit(self.progress_bus, "tool", step, f"Running {spec.name}", status="working", pct=0,
              meta={"tool": spec.name, "tier": tier})

        # 5. Handler
        try:
            result = spec.handler(call_args, call_ctx)
            if not isinstance(result, dict):
                result = {"result": result}
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            _emit(self.progress_bus, "tool", step, err, status="error", meta={"tool": spec.name, "tier": tier})
            self._notify_incident(spec.name, err, call_args, call_ctx)
            return {"error": err, "code": "handler_exception", "tool": spec.name}

        # 5b. A handler that previews its own change parks through the same gate
        if result.get("status") == "needs_approval" and not call_ctx.get("approved"):
            handler_tier = int(result.get("tier") or 2)
            carry = dict(result.get("approval_ctx") or {})
            if 2 <= handler_tier < 4 and self._scope_allows(scope_key, handler_tier):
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

            parked = _propose(self.approval_queue, spec, call_args, handler_tier, retry_handler,
                              summary=str(result.get("summary") or ""),
                              detail=str(result.get("detail") or result.get("diff") or ""))
            parked["click_only"] = bool(result.get("click_only", handler_tier >= 4))
            _emit(self.progress_bus, "approval", spec.progress_label or spec.label,
                  f"Waiting for Tier {handler_tier} approval", status="waiting_approval",
                  meta={"tool": spec.name, "tier": handler_tier, "click_only": parked["click_only"]})
            return parked

        # 6. Optional Verify-After-Act
        verify_hook = spec.verify or call_ctx.get("verify_after_act")
        if callable(verify_hook) and not result.get("error"):
            try:
                if (vres := verify_hook(call_args, result, call_ctx)) is not None:
                    result = {**result, "verification": vres}
                    # A failed postcondition is a failed tool call, not a successful
                    # action with an informational warning. Propagate it to callers
                    # and the progress bus so missions cannot report false success.
                    if isinstance(vres, dict) and vres.get("ok") is False and not result.get("error"):
                        result["error"] = str(vres.get("error") or "Post-action verification failed.")
                        result["code"] = "verification_failed"
            except Exception as exc:
                verify_error = f"Verification failed: {type(exc).__name__}: {exc}"
                result = {**result, "verification": {"ok": False, "error": str(exc)}}
                if not result.get("error"):
                    result["error"] = verify_error
                    result["code"] = "verification_failed"

        # 7. Optional Trimtok Fold (fail-open)
        tk_kind = spec.trimtok_kind or call_ctx.get("trimtok_kind")
        if tk_kind and self.trimtok_bridge is not None:
            result = _fold_trimtok(self.trimtok_bridge, result, str(tk_kind))

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        # 8. ProgressBus Emit (done/error) + Incident Callback on errors and failed postconditions.
        verification = result.get("verification")
        verification_failed = isinstance(verification, dict) and verification.get("ok") is False
        if result.get("error") or result.get("ok") is False or verification_failed:
            err_msg = str(result.get("error") or (
                verification.get("error") if verification_failed else ""
            ) or "tool returned ok=False")
            _emit(self.progress_bus, "tool", step, err_msg[:200], status="error",
                  meta={"tool": spec.name, "tier": tier, "elapsed_ms": elapsed_ms})
            self._notify_incident(spec.name, err_msg, call_args, call_ctx)
        else:
            _emit(self.progress_bus, "tool", step, f"Finished {spec.name}", status="done", pct=100,
                  meta={"tool": spec.name, "tier": tier, "elapsed_ms": elapsed_ms})
        return result
