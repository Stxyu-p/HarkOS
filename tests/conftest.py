"""Shared fixtures: a throwaway standalone HARK_HOME per test (zero Hermes dependency)."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An isolated standalone HARK_HOME directory with config.json and optional env keys."""
    for name in ("GEMINI_LIVE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "HARK_KEYS_PATH"):
        monkeypatch.delenv(name, raising=False)
    h = tmp_path / "home"
    (h / "memories").mkdir(parents=True)
    monkeypatch.setenv("HARK_HOME", str(h))
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    def bind():
        pass

    def write(config: str = "", env: str = "") -> Path:
        # Accept legacy YAML snippets or JSON in existing tests without breaking callers.
        cfg_obj = {}
        if config.strip().startswith("{"):
            try:
                cfg_obj = json.loads(config)
            except ValueError:
                cfg_obj = {}
        (h / "config.json").write_text(json.dumps(cfg_obj), encoding="utf-8")
        (h / ".env").write_text(env, encoding="utf-8")
        for name in ("GEMINI_LIVE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            monkeypatch.delenv(name, raising=False)
        for line in env.splitlines():
            raw = line.strip()
            if not raw or raw.startswith("#") or "=" not in raw:
                continue
            k, v = raw.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k:
                monkeypatch.setenv(k, v)
        return h

    write()
    h_obj = type("Home", (), {"path": h, "write": staticmethod(write), "bind": staticmethod(bind)})
    yield h_obj


@pytest.fixture
def core():
    import hark_core
    return importlib.reload(hark_core)
