"""Compatibility shim — canonical implementation is ``hark.tools.hotkey``."""

import sys as _sys

from hark.tools import hotkey as _impl

_sys.modules[__name__] = _impl

