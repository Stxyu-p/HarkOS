"""Unified Reusable Forge for Hark Wave 2.

Provides a single governed, versioned, self-healing user-space store for:
- ``routine``: declarative multi-step recipes & Voice Routines
- ``script``:  Tier-4 fail-closed sandboxed Python micro-tools
- ``adapter``: CSS-validated site/app selector maps for ``bsk_driver``
- ``widget``:  pure HTML-escaped CSS + inline animated SVG Visual Widgets (zero ``<script>``)
"""

from hark.forge.store import FORGE_STORE, ForgeStore, VALID_KINDS, validate_css_selector
from hark.forge.widgets import STRICT_WIDGET_CSP, render_widget, validate_widget_html
from hark.forge.router import find_overlap, resolve_forge_item
from hark.forge.sandbox import run_sandboxed_script, validate_script_ast
from hark.forge.evolver import (
    ALLOWED_ROUTINE_TOOLS,
    BANNED_MODELS,
    ForgeEvolver,
    check_model_allowed,
    compute_routine_max_tier,
    execute_routine,
    verify_forge_item,
)

__all__ = [
    "ALLOWED_ROUTINE_TOOLS",
    "BANNED_MODELS",
    "FORGE_STORE",
    "ForgeEvolver",
    "ForgeStore",
    "STRICT_WIDGET_CSP",
    "VALID_KINDS",
    "check_model_allowed",
    "compute_routine_max_tier",
    "execute_routine",
    "find_overlap",
    "render_widget",
    "resolve_forge_item",
    "run_sandboxed_script",
    "validate_css_selector",
    "validate_script_ast",
    "validate_widget_html",
    "verify_forge_item",
]
