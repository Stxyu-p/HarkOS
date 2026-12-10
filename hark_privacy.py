"""Compatibility shim — canonical implementation is ``hark.core.privacy``."""

from hark.core.privacy import *  # noqa: F401,F403
from hark.core.privacy import (  # noqa: F401
    MAX_EXPORT_BYTES,
    activity_manifest,
    delete_activity,
    export_activity,
    sanitize_event_log,
)
