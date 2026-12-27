"""Compatibility alias; see ``reelfactory.scripting.evals``."""
import sys

from .scripting import evals as _module

sys.modules[__name__] = _module
