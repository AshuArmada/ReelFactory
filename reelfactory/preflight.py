"""Compatibility alias; see ``reelfactory.jobs.preflight``."""
import sys

from .jobs import preflight as _module

sys.modules[__name__] = _module
