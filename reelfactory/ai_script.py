"""Compatibility alias; see ``reelfactory.scripting.ai_script``."""
import sys

from .scripting import ai_script as _module

sys.modules[__name__] = _module
