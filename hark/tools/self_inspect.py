"""Live Self-Manifest and Self-Inspection subsystem for hark Wave 1.

Provides a compact, bounded runtime self-awareness snapshot (<= 880 chars / ~220 tokens)
injected into the Gemini Live system instruction so hark always knows its active
workspace projects, Brain, key pool health, Trinity bridges, browser driver, and
recurring recent tool incidents.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

MAX_MANIFEST_CHARS = 880
MAX_WORKSPACE_PROJECTS = 20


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


def build_live_self_manifest(
    settings: dict[str, Any],
    *,
    workspace_root: Optional[Path] = None,
    pool_summary: Optional[dict[str, Any]] = None,
    trinity: Optional[dict[str, Any]] = None,
    incidents: Optional[list[dict[str, Any]]] = None,
    browser_backend: str = "playwright",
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
            proj_str = ", ".join(projects)
            lines.append(f"- Workspace ({workspace_root}): {proj_str}")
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

    text = "\n".join(lines)
    if len(text) > MAX_MANIFEST_CHARS:
        text = text[: MAX_MANIFEST_CHARS - 3].rstrip() + "..."
    return text
