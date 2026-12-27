"""Compatibility alias; see ``reelfactory.workflows.script_graph``."""
import sys

from .workflows import script_graph as _module

sys.modules[__name__] = _module
