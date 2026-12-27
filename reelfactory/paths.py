"""Compatibility alias; see ``reelfactory.runtime.paths``."""
import sys

from .runtime import paths as _module

sys.modules[__name__] = _module
