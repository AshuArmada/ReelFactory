"""Compatibility alias; see ``reelfactory.providers.research.research``."""
import sys

from .providers.research import research as _module

sys.modules[__name__] = _module
