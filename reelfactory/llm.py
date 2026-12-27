"""Compatibility alias; see ``reelfactory.providers.llm.base``."""
import sys

from .providers.llm import base as _module

sys.modules[__name__] = _module
