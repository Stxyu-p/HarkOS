from __future__ import annotations

import sys
import types

import pytest

import hark_credentials


def _fake_keyring(monkeypatch, store=None, backend_module="keyring.backends.macOS"):
    values = store if store is not None else {}
    backend_type = type("SecureBackend", (), {"priority": 1, "__module__": backend_module})
    backend = backend_type()
    module = types.SimpleNamespace(
        get_keyring=lambda: backend,
        get_password=lambda service, account: values.get((service, account)),
        set_password=lambda service, account, value: values.__setitem__((service, account), value),
        delete_password=lambda service, account: values.pop((service, account), None),
    )
    monkeypatch.setitem(sys.modules, "keyring", module)
    return values


def test_credential_adapter_uses_os_keyring_without_creating_files(tmp_path, monkeypatch):
    values = _fake_keyring(monkeypatch)

    assert hark_credentials.credential_store_status()["available"] is True
    hark_credentials.set_gemini_live_api_key("AIza-example-secret")
    assert hark_credentials.get_gemini_live_api_key() == "AIza-example-secret"
    assert list(tmp_path.iterdir()) == []
    assert "AIza-example-secret" not in repr(hark_credentials.credential_store_status())
    assert hark_credentials.delete_gemini_live_api_key() is True
    assert hark_credentials.get_gemini_live_api_key() == ""
    assert values == {}


def test_credential_adapter_rejects_plaintext_keyring_backends(monkeypatch):
    _fake_keyring(monkeypatch, backend_module="keyrings.alt.file")

    status = hark_credentials.credential_store_status()
    assert status["available"] is False
    with pytest.raises(hark_credentials.CredentialStoreUnavailable):
        hark_credentials.set_gemini_live_api_key("secret")


def test_credential_adapter_rejects_blank_multiline_and_oversized_values(monkeypatch):
    _fake_keyring(monkeypatch)
    for value in ("", "  ", "secret\nnext", "x" * 4097):
        with pytest.raises(ValueError):
            hark_credentials.set_gemini_live_api_key(value)


def test_host_resolves_os_keyring_after_existing_sources(monkeypatch):
    monkeypatch.setenv("HARK_STANDALONE", "1")
    import hark_host

    _fake_keyring(monkeypatch)
    hark_credentials.set_gemini_live_api_key("keyring-secret")
    for name in ("GEMINI_LIVE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    pool = types.SimpleNamespace(load_pool_keys=lambda: [])
    assert hark_host.resolve_api_key(("GEMINI_LIVE_API_KEY",), pool) == ("keyring-secret", "keyring")

    monkeypatch.setenv("GEMINI_LIVE_API_KEY", "environment-secret")
    assert hark_host.resolve_api_key(("GEMINI_LIVE_API_KEY",), pool) == ("environment-secret", "env:GEMINI_LIVE_API_KEY")

    pool.load_pool_keys = lambda: ["pool-secret"]
    assert hark_host.resolve_api_key(("GEMINI_LIVE_API_KEY",), pool) == ("pool-secret", "key_pool")
