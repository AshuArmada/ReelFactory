"""Compatibility alias; see ``reelfactory.providers.llm.local``."""
import sys

from .providers.llm import local as _module

sys.modules[__name__] = _module
