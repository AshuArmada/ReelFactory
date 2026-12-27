"""Compatibility alias; see ``reelfactory.providers.llm.langchain_adapter``."""
import sys

from .providers.llm import langchain_adapter as _module

sys.modules[__name__] = _module
