"""Compatibility alias; see ``reelfactory.jobs.runner``."""
import sys

from .jobs import runner as _module

sys.modules[__name__] = _module
