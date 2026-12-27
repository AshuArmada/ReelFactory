"""Compatibility alias; see ``reelfactory.jobs.publish``."""
import sys

from .jobs import publish as _module

sys.modules[__name__] = _module
