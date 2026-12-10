"""Credential-write boundary pins, now asserted over real HTTP (Task 6 R3).

The old pins called ``_require_loopback_credential_write`` directly and
expected ``fastapi.HTTPException``; the helper raises ``hark.http.
HttpError`` since Task 5, which the stdlib router renders as
``{"detail": ...}``. Asserting status + exact detail over the wire is
strictly stronger (proves wire behavior, not just the exception type).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import hark_api as plugin_api


def _credentials_client(serve_router):
    return serve_router(plugin_api)


def test_credential_write_rejects_non_loopback_clients(serve_router):
    client = serve_router(plugin_api, client_host="192.168.1.8")
    res = client.post(
        "/api/plugins/hark/setup/credentials",
        json={"api_key": "must-not-store"},
    )
    assert res.status_code == 403
    assert res.json()["detail"] == "Credential changes are only allowed from this device."


def test_credential_write_rejects_remote_origins(serve_router):
    client = serve_router(plugin_api)
    res = client.post(
        "/api/plugins/hark/setup/credentials",
        json={"api_key": "must-not-store"},
        headers={"Origin": "https://attacker.example"},
    )
    assert res.status_code == 403
    assert res.json()["detail"] == "Credential changes require a localhost origin."


class FakeRequest:
    def __init__(self, host):
        self.client = SimpleNamespace(host=host)
        self.headers = {}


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
