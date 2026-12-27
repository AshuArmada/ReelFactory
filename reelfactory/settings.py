"""Compatibility alias; see ``reelfactory.runtime.settings``."""
import sys

from .runtime import settings as _module

sys.modules[__name__] = _module
