"""Compatibility shim — canonical implementation is ``hark.tools.mcp_oauth``."""

import sys as _sys

from hark.tools import mcp_oauth as _impl

_sys.modules[__name__] = _impl

