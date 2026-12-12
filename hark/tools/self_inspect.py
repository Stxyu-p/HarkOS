"""Live Self-Manifest, Self-Inspection tool, and Fuzzy Workspace Path Resolver for hark Wave 1."""

from __future__ import annotations

import difflib
from pathlib import Path
import sys
from typing import Any, Optional

MAX_MANIFEST_CHARS = 880
MAX_WORKSPACE_PROJECTS = 20

SAFE_CONFIGURE_KEYS: frozenset[str] = frozenset({
    "primary_language",
    "turn_detection",
    "model",
    "voice",
    "persona",
    "screen_look",
    "deep_think_voice",
    "visual_widgets_mode",
})
PERIMETER_CONFIGURE_KEYS: frozenset[str] = frozenset({
    "project_root",
    "voice_approval",
    "browser_tools",
})
ALLOWED_CONFIGURE_KEYS: frozenset[str] = SAFE_CONFIGURE_KEYS | PERIMETER_CONFIGURE_KEYS


def _hark_core() -> Any:
    return sys.modules.get("hark_core")


def list_workspace_projects(workspace_root: Optional[Path], limit: int = MAX_WORKSPACE_PROJECTS) -> list[str]:
    """Return sorted non-hidden top-level project directory names inside workspace_root."""
    if workspace_root is None:
        return []
    try:
        root = Path(workspace_root).expanduser()
        if not root.is_dir():
            return []
        names = sorted(
            p.name for p in root.iterdir()
            if p.is_dir() and not p.name.startswith(".") and p.name != "__pycache__"
        )
        return names[:max(1, int(limit))]
    except OSError:
        return []


def resolve_fuzzy_workspace_path(
    raw_path: str,
    workspace_root: Optional[Path],
    dictionary: Optional[dict[str, Any]] = None,
    *,
    min_ratio: float = 0.70,
) -> tuple[Optional[Path], list[str]]:
    """Resolve a spoken/typo relative workspace path via dictionary + fuzzy top-level directory match."""
    text = str(raw_path or "").strip()
    if not text or workspace_root is None:
        return None, []
    root = Path(workspace_root).expanduser()
    if not root.is_dir():
        return None, []

    parts = Path(text).parts
    if not parts:
        return None, []
    head = parts[0]
    tail = parts[1:]

    # 1. Personal dictionary phonetic_map / aliases check (exact casefold)
    dct = dictionary if isinstance(dictionary, dict) else {}
    lookup_maps = [dct.get("phonetic_map") or {}, dct.get("aliases") or {}]
    head_cf = head.casefold()
    for mapping in lookup_maps:
        if not isinstance(mapping, dict):
            continue
        for spoken, target in mapping.items():
            if str(spoken or "").strip().casefold() == head_cf and str(target or "").strip():
                cand = root / str(target).strip()
                if tail:
                    cand = cand.joinpath(*tail)
                if cand.exists():
                    return cand, [str(target).strip()]

    # 2. Fuzzy match top-level project folders
    projects = list_workspace_projects(root, limit=100)
    if not projects:
        return None, []
    scored: list[tuple[float, str]] = []
    for name in projects:
        name_cf = name.casefold()
        seq = difflib.SequenceMatcher(None, head_cf, name_cf).ratio()
        prefix_len = 0
        for ch_a, ch_b in zip(head_cf, name_cf):
            if ch_a == ch_b:
                prefix_len += 1
            else:
                break
        prefix_bonus = 0.15 if prefix_len >= 4 else (0.08 if prefix_len == 3 else 0.0)
        scored.append((min(1.0, seq + prefix_bonus), name))
    scored.sort(key=lambda item: item[0], reverse=True)
    suggestions = [name for ratio, name in scored[:3] if ratio >= 0.45]

    top_ratio, top_name = scored[0]
    second_ratio = scored[1][0] if len(scored) > 1 else 0.0
    if top_ratio >= min_ratio and (top_ratio - second_ratio >= 0.10 or top_ratio >= 0.85):
        cand = root / top_name
        if tail:
            cand = cand.joinpath(*tail)
        if cand.exists():
            return cand, suggestions
    return None, suggestions


def _infer_app_focus(active_app: str) -> str:
    low = str(active_app or "").strip().lower()
    if not low:
        return ""
    if any(k in low for k in ("code", "cursor", "pycharm", "terminal", "powershell", "wt", "idea")):
        return "coding (prefer files/shell/mission)"
    if any(k in low for k in ("youtube", "spotify", "music")):
        return "media (prefer browser media_tab)"
    if any(k in low for k in ("chrome", "edge", "firefox", "brave")):
        return "web (prefer browser read/scroll/tabs)"
    return ""


def build_live_self_manifest(
    settings: dict[str, Any],
    *,
    workspace_root: Optional[Path] = None,
    pool_summary: Optional[dict[str, Any]] = None,
    trinity: Optional[dict[str, Any]] = None,
    incidents: Optional[list[dict[str, Any]]] = None,
    browser_backend: str = "playwright",
    active_app: str = "",
    forge_count: int = 0,
) -> str:
    """Build a compact <= 880-char runtime self-manifest for system prompt injection."""
    lines: list[str] = ["Live runtime self-manifest (ground truth):"]

    persona = str(settings.get("persona") or "mika")
    lang = str(settings.get("primary_language") or "auto")
    brain_mode = str(settings.get("brain_mode") or "auto")
    brain_model = str(settings.get("brain_model") or "").strip()
    brain_desc = f"{brain_mode}/{brain_model}" if brain_model else brain_mode

    pool = pool_summary or {}
    total_keys = int(pool.get("keys") or 0)
    avail_keys = int(pool.get("available") if pool.get("available") is not None else total_keys)
    pool_desc = f"{avail_keys}/{total_keys} keys" if total_keys > 0 else "single/env key"

    lines.append(
        f"- Runtime: persona={persona}, lang={lang}, brain={brain_desc}, "
        f"pool={pool_desc}, browser={browser_backend or 'playwright'}."
    )

    if workspace_root is not None:
        projects = list_workspace_projects(workspace_root)
        if projects:
            lines.append(f"- Workspace ({workspace_root}): {', '.join(projects)}")
        else:
            lines.append(f"- Workspace: {workspace_root}")

    if isinstance(trinity, dict):
        plugins = trinity.get("plugins") if isinstance(trinity.get("plugins"), dict) else trinity
        ready = [
            name for name, info in plugins.items()
            if isinstance(info, dict) and info.get("enabled") and info.get("available")
        ]
        if ready:
            lines.append(f"- Trinity ready: {', '.join(sorted(ready))}")

    recurring = [
        inc for inc in (incidents or [])
        if isinstance(inc, dict) and int(inc.get("count") or 0) >= 2
    ][:3]
    if recurring:
        brief = "; ".join(
            f"{str(inc.get('tool') or '?')}({int(inc.get('count') or 0)}x: {str(inc.get('error') or '')[:55]})"
            for inc in recurring
        )
        lines.append(f"- Recent recurring errors (avoid repeating): {brief}")

    focus_hint = _infer_app_focus(active_app)
    extras: list[str] = []
    if focus_hint:
        extras.append(f"Focus: {focus_hint}")
    if forge_count > 0:
        extras.append(f"Forge: {int(forge_count)} items")
    if extras:
        lines.append("- " + " | ".join(extras))

    text = "\n".join(lines)
    if len(text) > MAX_MANIFEST_CHARS:
        text = text[: MAX_MANIFEST_CHARS - 3].rstrip() + "..."
    return text


def self_inspect_mutating(args: dict[str, Any], _ctx: dict[str, Any]) -> bool:
    """self_inspect: status is free; any configure (perimeter or not) is mutating."""
    action = str((args or {}).get("action") or "status").strip().lower()
    if action == "status":
        return False
    if action == "configure":
        key = str((args or {}).get("key") or "").strip()
        return True
    return False


def self_inspect_validate(args: dict[str, Any], _ctx: Any) -> Optional[dict[str, Any]]:
    action = str((args or {}).get("action") or "status").strip().lower()
    if action not in ("status", "configure"):
        return {"error": "self_inspect action must be 'status' or 'configure'.", "code": "invalid_arg", "tool": "self_inspect"}
    if action == "configure":
        key = str((args or {}).get("key") or "").strip()
        if not key:
            return {"error": "self_inspect configure requires key.", "code": "missing_arg", "tool": "self_inspect"}
        if key not in ALLOWED_CONFIGURE_KEYS:
            return {
                "error": f"Setting '{key}' cannot be changed via self_inspect (secrets and fs_access_mode are forbidden).",
                "code": "invalid_arg",
                "tool": "self_inspect",
                "allowed_keys": sorted(ALLOWED_CONFIGURE_KEYS),
            }
        if "value" not in (args or {}):
            return {"error": "self_inspect configure requires value.", "code": "missing_arg", "tool": "self_inspect"}
    return None


def run_self_inspect(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Inspect live hark runtime status or safely update one allowlisted non-secret setting."""
    action = str((args or {}).get("action") or "status").strip().lower()
    core = _hark_core()

    if action == "configure":
        key = str((args or {}).get("key") or "").strip()
        if not key:
            return {"error": "key is required for self_inspect configure."}
        if key not in ALLOWED_CONFIGURE_KEYS:
            return {
                "error": f"Setting '{key}' cannot be changed via self_inspect (secrets and fs_access_mode are forbidden).",
                "allowed_keys": sorted(ALLOWED_CONFIGURE_KEYS),
            }
        if "value" not in (args or {}):
            return {"error": "value is required for self_inspect configure."}
        if core is None:
            return {"error": "core unavailable"}
        raw_val = args["value"]
        default_val = core.DEFAULT_SETTINGS.get(key)
        if isinstance(default_val, bool) and isinstance(raw_val, str):
            raw_val = raw_val.strip().lower() in ("1", "true", "yes", "on")
        try:
            updated = core.save_settings({key: raw_val})
            return {"status": "updated", "key": key, "value": updated.get(key)}
        except Exception as exc:
            return {"error": f"Could not update '{key}': {exc}"}

    if action != "status":
        return {"error": "self_inspect action must be 'status' or 'configure'."}

    if core is None:
        return {"status": "ok", "note": "core unavailable"}

    settings = core.load_settings()
    catalog = core.tool_catalog(settings)
    active_tools = [t["declaration"]["name"] for t in catalog]
    disabled_tools = core._tools().REGISTRY.disabled_tools(settings)
    if not settings.get("screen_look", False):
        disabled_tools = [*disabled_tools, ("look", "screen_look")]

    workspace_root = core._project_root()
    pool_status = core._pool().POOL.status() if hasattr(core._pool(), "POOL") else {}
    trinity = core.trinity_info(settings)
    incidents = core.get_evolution_engine().list_incidents(limit=8)
    pending_approvals = [it.to_dict() for it in core.APPROVAL_QUEUE.list_pending()]
    active_missions = [
        m for m in core.MISSION_RUNNER.list_missions()
        if m.get("state") not in ("done", "failed", "cancelled", "interrupted")
    ]
    latency: dict[str, Any] = {}
    try:
        from hark.core.telemetry import latency_summary
        latency = latency_summary()
    except Exception:
        pass

    bsk_backend = "playwright"

    return {
        "status": "ok",
        "version": getattr(core, "VERSION", ""),
        "persona": settings.get("persona"),
        "primary_language": settings.get("primary_language"),
        "ui_language": settings.get("ui_language", "th"),
        "brain": {"mode": settings.get("brain_mode"), "model": settings.get("brain_model")},
        "pool": pool_status,
        "browser_backend": bsk_backend,
        "workspace_root": str(workspace_root) if workspace_root else "",
        "workspace_projects": list_workspace_projects(workspace_root),
        "active_tools": active_tools,
        "disabled_tools": [{"tool": n, "setting": s} for n, s in disabled_tools],
        "trinity": trinity.get("plugins", {}),
        "active_missions": len(active_missions),
        "pending_approvals": len(pending_approvals),
        "recent_incidents": [
            {"tool": i.get("tool"), "count": i.get("count", 1), "error": str(i.get("error") or "")[:120]}
            for i in incidents[:5]
        ],
        "latency": latency,
    }
