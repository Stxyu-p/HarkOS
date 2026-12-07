"""Canonical per-user storage paths for HARK.

The resolver is deliberately standard-library-only and preserves an existing
legacy ~/.hark profile in place. It never moves, copies, or deletes data.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional, Union


@dataclass(frozen=True)
class UserPaths:
    """Resolved paths for one local HARK user profile."""

    root: Path
    source: str
    legacy: bool = False

    @property
    def config_file(self) -> Path:
        return self.root / "config.json"

    @property
    def mcp_config_file(self) -> Path:
        return self.root / "mcp.json"

    @property
    def api_keys_file(self) -> Path:
        return self.root / "keys.json"

    @property
    def continuity_file(self) -> Path:
        return self.root / "sessions.jsonl"


def _absolute(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except OSError:
        return path.expanduser().absolute()


def _legacy_profile_exists(path: Path) -> bool:
    """Recognize known HARK files without claiming an unrelated ~/.hark directory."""
    markers = (
        "config.json", "mcp.json", "keys.json", "sessions.jsonl",
        "dictionary.json", "vectors.sqlite", "profile.yaml", "timers.json", "evolution", "snapshots", "hark",
    )
    try:
        return path.is_dir() and any((path / marker).exists() for marker in markers)
    except OSError:
        return False


def resolve_user_paths(
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Union[Path, str]] = None,
    platform: Optional[str] = None,
) -> UserPaths:
    """Resolve HARK's per-user data root for Windows, macOS, and Linux.

    HARK_HOME remains the highest-priority unified-root override. Without it,
    a non-empty ~/.hark is retained for backwards compatibility.
    """
    env = os.environ if environ is None else environ
    home_path = _absolute(Path(home) if home is not None else Path.home())
    platform_name = (platform or sys.platform).lower()

    override = str(env.get("HARK_HOME") or "").strip()
    if override:
        return UserPaths(_absolute(Path(override)), "environment:HARK_HOME", False)

    legacy_root = home_path / ".hark"
    if _legacy_profile_exists(legacy_root):
        return UserPaths(legacy_root, "legacy:.hark", True)

    if platform_name.startswith("win"):
        local_app_data = str(env.get("LOCALAPPDATA") or "").strip()
        roaming_app_data = str(env.get("APPDATA") or "").strip()
        base = local_app_data or roaming_app_data
        root = (_absolute(Path(base)) if base else home_path / "AppData" / "Local") / "Hark"
        source = "windows:LOCALAPPDATA" if local_app_data else (
            "windows:APPDATA" if roaming_app_data else "windows:home-fallback"
        )
    elif platform_name == "darwin":
        root = home_path / "Library" / "Application Support" / "Hark"
        source = "macos:Application Support"
    else:
        xdg_data = str(env.get("XDG_DATA_HOME") or "").strip()
        xdg_path = Path(xdg_data).expanduser() if xdg_data else None
        if xdg_path is not None and xdg_path.is_absolute():
            root = _absolute(xdg_path) / "hark"
            source = "linux:XDG_DATA_HOME"
        else:
            root = home_path / ".local" / "share" / "hark"
            source = "linux:home-fallback"

    return UserPaths(_absolute(root), source, False)


def user_data_dir(
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Union[Path, str]] = None,
    platform: Optional[str] = None,
) -> Path:
    """Return only the canonical HARK user-data root."""
    return resolve_user_paths(environ=environ, home=home, platform=platform).root


def default_api_keys_path(
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Union[Path, str]] = None,
    platform: Optional[str] = None,
) -> Path:
    """Return the key-pool path, preserving an existing legacy key file."""
    env = os.environ if environ is None else environ
    override = str(env.get("HARK_KEYS_PATH") or "").strip()
    if override:
        return _absolute(Path(override))

    preferred = resolve_user_paths(environ=env, home=home, platform=platform).api_keys_file
    home_path = _absolute(Path(home) if home is not None else Path.home())
    legacy = home_path / ".config" / "gemini-api" / "keys.json"
    if not preferred.is_file() and legacy.is_file():
        return legacy
    return preferred
