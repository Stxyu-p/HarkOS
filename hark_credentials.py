"""Compatibility shim — canonical implementation is ``hark.core.credentials``."""

from hark.core.credentials import *  # noqa: F401,F403
from hark.core.credentials import (  # noqa: F401
    ACCOUNT_NAME,
    MAX_CREDENTIAL_LENGTH,
    SERVICE_NAME,
    CredentialStoreUnavailable,
    credential_store_status,
    delete_gemini_live_api_key,
    get_gemini_live_api_key,
    set_gemini_live_api_key,
)
