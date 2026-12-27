"""Compatibility alias; see ``reelfactory.providers.llm.gemini``."""
import sys

from .providers.llm import gemini as _module

sys.modules[__name__] = _module
