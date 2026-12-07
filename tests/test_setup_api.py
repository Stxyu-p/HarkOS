from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from dashboard import plugin_api


class FakeRequest:
    def __init__(self, host):
        self.client = SimpleNamespace(host=host)
        self.headers = {}


def test_credential_write_rejects_non_loopback_clients():
    with pytest.raises(HTTPException) as exc:
        plugin_api._require_loopback_credential_write(FakeRequest("192.168.1.8"))
    assert exc.value.status_code == 403


def test_credential_write_rejects_remote_origins():
    request = FakeRequest("127.0.0.1")
    request.headers["origin"] = "https://attacker.example"
    with pytest.raises(HTTPException) as exc:
        plugin_api._require_loopback_credential_write(request)
    assert exc.value.status_code == 403


def test_setup_credential_endpoint_never_echoes_the_secret(monkeypatch):
    stored = []
    class FakeHost:
        @staticmethod
        def is_standalone():
            return True
    class FakeCore:
        @staticmethod
        def _host():
            return FakeHost()
        @staticmethod
        def resolve_api_key():
            return (("not-returned-to-client", "keyring") if stored else ("", ""))
    monkeypatch.setattr(plugin_api, "_core", lambda: FakeCore)
    monkeypatch.setattr(plugin_api, "set_gemini_live_api_key", lambda value: stored.append(value))
    monkeypatch.setattr(plugin_api, "credential_store_status", lambda: {"available": True, "backend": "SecureBackend", "reason": ""})

    response = asyncio.run(
        plugin_api.post_setup_credentials({"api_key": "do-not-echo-this"}, FakeRequest("127.0.0.1"))
    )
    assert response["stored"] is True
    assert response["configured"] is True
    assert "do-not-echo-this" not in repr(response)
    assert stored == ["do-not-echo-this"]
