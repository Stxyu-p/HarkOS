"""Standalone host adapter for hark.

Resolves the OS-native per-user data directory via ``hark_paths.resolve_user_paths()``,
persists settings to ``config.json``, and resolves API keys strictly from the
key pool, environment variables, or the OS credential store (never plaintext).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, Optional, Sequence
import uuid

logger = logging.getLogger(__name__)
_SETTINGS_LOCK = threading.Lock()


def is_standalone() -> bool:
    """hark runs strictly as a standalone application."""
    return True


def mode() -> str:
    return "standalone"


def home_dir() -> Path:
    from hark_paths import resolve_user_paths
    return resolve_user_paths().root


def _standalone_config_path() -> Path:
    return home_dir() / "config.json"


def read_raw_settings(_plugin_id: str = "hark") -> dict[str, Any]:
    path = _standalone_config_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        logger.debug("hark_host: standalone config unreadable (%s)", exc)
        return {}


def write_settings_patch(_plugin_id: str, clean: dict[str, Any]) -> None:
    path = _standalone_config_path()
    with _SETTINGS_LOCK:
        current = read_raw_settings(_plugin_id)
        current.update(clean)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def resolve_api_key(env_names: Sequence[str], pool_module: Any = None) -> tuple[Optional[str], Optional[str]]:
    """Resolve a Gemini API key from key pool, environment variables, or OS keyring."""
    if pool_module is not None:
        pool_keys = pool_module.load_pool_keys()
        if pool_keys:
            return pool_keys[0], "key_pool"
    for name in env_names:
        val = os.environ.get(name, "").strip()
        if val:
            return val, f"env:{name}"
    try:
        from hark_credentials import get_gemini_live_api_key
        val = get_gemini_live_api_key()
        if val:
            return val, "keyring"
    except Exception as exc:
        logger.debug("hark_host: OS credential store unavailable (%s)", type(exc).__name__)
    return None, None
