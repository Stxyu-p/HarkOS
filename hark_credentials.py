"""OS-managed credential storage for HARK Standalone.

This module deliberately has no file-based fallback. It accepts only keyring's
native Windows, macOS, Secret Service, or KWallet backends; plaintext/keyrings.alt
backends are rejected.
"""
from __future__ import annotations

from typing import Any

SERVICE_NAME = "hark"
ACCOUNT_NAME = "gemini-live-api-key"
MAX_CREDENTIAL_LENGTH = 4096

_SECURE_BACKEND_PREFIXES = (
    "keyring.backends.windows",
    "keyring.backends.macos",
    "keyring.backends.secretservice",
    "keyring.backends.kwallet",
)


class CredentialStoreUnavailable(RuntimeError):
    """Raised when no supported OS credential manager can be used."""


def _load_keyring() -> tuple[Any, Any]:
    try:
        import keyring
    except ImportError:
        raise CredentialStoreUnavailable(
            "The optional keyring package is not installed. Install requirements-standalone.txt."
        ) from None
    try:
        backend = keyring.get_keyring()
        module = type(backend).__module__.lower()
        priority = getattr(backend, "priority", 0)
        if not isinstance(priority, (int, float)) or priority <= 0:
            raise CredentialStoreUnavailable("No supported OS credential manager is available.")
        if not any(module.startswith(prefix) for prefix in _SECURE_BACKEND_PREFIXES):
            raise CredentialStoreUnavailable(
                "The selected credential backend is not an approved OS credential manager."
            )
        return keyring, backend
    except CredentialStoreUnavailable:
        raise
    except Exception:
        raise CredentialStoreUnavailable("Could not access the OS credential manager.") from None


def credential_store_status() -> dict[str, Any]:
    try:
        _keyring, backend = _load_keyring()
    except CredentialStoreUnavailable as exc:
        return {"available": False, "backend": "", "reason": str(exc)}
    return {"available": True, "backend": type(backend).__name__, "reason": ""}


def get_gemini_live_api_key() -> str:
    try:
        keyring, _backend = _load_keyring()
        value = keyring.get_password(SERVICE_NAME, ACCOUNT_NAME)
        return str(value).strip() if value else ""
    except Exception:
        # Keychain may be locked or unavailable at runtime; do not log or expose secret material.
        return ""


def set_gemini_live_api_key(value: Any) -> None:
    if not isinstance(value, str):
        raise ValueError("api_key must be a string.")
    secret = value.strip()
    if not secret or len(secret) > MAX_CREDENTIAL_LENGTH or "\n" in secret or "\r" in secret:
        raise ValueError("Enter a valid API key (maximum 4096 characters, single line).")
    try:
        keyring, _backend = _load_keyring()
        keyring.set_password(SERVICE_NAME, ACCOUNT_NAME, secret)
        stored = keyring.get_password(SERVICE_NAME, ACCOUNT_NAME)
        if stored != secret:
            raise CredentialStoreUnavailable("The OS credential manager did not verify the saved key.")
    except ValueError:
        raise
    except CredentialStoreUnavailable:
        raise
    except Exception:
        raise CredentialStoreUnavailable("Could not save the key in the OS credential manager.") from None


def delete_gemini_live_api_key() -> bool:
    try:
        keyring, _backend = _load_keyring()
        existing = keyring.get_password(SERVICE_NAME, ACCOUNT_NAME)
        if not existing:
            return False
        keyring.delete_password(SERVICE_NAME, ACCOUNT_NAME)
        return True
    except CredentialStoreUnavailable:
        raise
    except Exception:
        raise CredentialStoreUnavailable("Could not remove the key from the OS credential manager.") from None
