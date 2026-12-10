"""Domain sub-routers mounted onto ``hark_api.router``."""

from __future__ import annotations

from .approvals import build_approvals_router
from .dictate import build_dictate_router
from .forge import build_forge_router
from .hotkeys import build_hotkeys_router
from .mcp import build_mcp_router
from .missions import build_missions_router
from .orb import build_orb_router
from .telemetry import build_telemetry_router

__all__ = [
    "build_approvals_router",
    "build_dictate_router",
    "build_forge_router",
    "build_hotkeys_router",
    "build_mcp_router",
    "build_missions_router",
    "build_orb_router",
    "build_telemetry_router",
]
