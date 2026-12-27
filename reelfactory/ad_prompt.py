"""Compatibility alias; see ``reelfactory.scripting.brief``."""
import sys

from .scripting import brief as _module

sys.modules[__name__] = _module
