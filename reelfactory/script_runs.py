"""Compatibility alias; see ``reelfactory.workflows.script_runs``."""
import sys

from .workflows import script_runs as _module

sys.modules[__name__] = _module
