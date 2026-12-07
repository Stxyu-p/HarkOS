"""Host adapter for hark: seamless Standalone mode + Native Hermes Bridge.

Automatically detects whether Hermes (``hermes_cli`` / ``hermes_constants``) is loaded in
this process, or switches to lightweight Standalone mode with an OS-native per-user data
root when Hermes is absent or ``HARK_STANDALONE=1`` is set. See ``docs/USER_DATA_PATHS.md``.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
from pathlib import Path
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)


def is_standalone() -> bool:
    """True when forced standalone via env or when Hermes runtime modules are unavailable."""
    raw = os.environ.get("HARK_STANDALONE", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return (
        importlib.util.find_spec("hermes_cli") is None
        or importlib.util.find_spec("hermes_constants") is None
    )


def mode() -> str:
    return "standalone" if is_standalone() else "hermes"


def home_dir() -> Path:
    if is_standalone():
        from hark_paths import resolve_user_paths
        return resolve_user_paths().root
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home())


def _standalone_config_path() -> Path:
    return home_dir() / "config.json"


def read_raw_settings(plugin_id: str) -> dict[str, Any]:
    if is_standalone():
        path = _standalone_config_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError) as exc:
            logger.debug("hark_host: standalone config unreadable (%s)", exc)
            return {}
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        return (((cfg.get("plugins") or {}).get("entries") or {}).get(plugin_id) or {}).get("settings") or {}
    except Exception as exc:
        logger.debug("hark_host: hermes config unreadable (%s)", exc)
        return {}


def write_settings_patch(plugin_id: str, clean: dict[str, Any]) -> None:
    if is_standalone():
        path = _standalone_config_path()
        current = read_raw_settings(plugin_id)
        current.update(clean)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
        return

    from hermes_cli.config import load_config_readonly, save_config
    cfg = load_config_readonly() or {}
    entry = cfg.setdefault("plugins", {}).setdefault("entries", {}).setdefault(plugin_id, {})
    settings = entry.setdefault("settings", {})
    settings.update(clean)
    save_config(cfg, merge_existing=False, strip_defaults=False)


def resolve_api_key(env_names: Sequence[str], pool_module: Any = None) -> tuple[Optional[str], Optional[str]]:
    """Resolve a Gemini API key from Hermes secret scope (Hermes mode) or pool/env (Standalone)."""
    if not is_standalone():
        try:
            from agent.secret_scope import get_secret
            for name in env_names:
                val = get_secret(name)
                if val and str(val).strip():
                    return str(val).strip(), name
        except Exception as exc:
            logger.debug("hark_host: hermes secret scope unavailable (%s)", exc)
        return None, None

    if pool_module is not None:
        pool_keys = pool_module.load_pool_keys()
        if pool_keys:
            return pool_keys[0], "key_pool"
    for name in env_names:
        val = os.environ.get(name, "").strip()
        if val:
            return val, f"env:{name}"
    # Secure OS credential storage is Standalone-only. Never fall back to a plaintext file.
    try:
        from hark_credentials import get_gemini_live_api_key
        val = get_gemini_live_api_key()
        if val:
            return val, "keyring"
    except Exception as exc:
        logger.debug("hark_host: OS credential store unavailable (%s)", type(exc).__name__)
    return None, None
