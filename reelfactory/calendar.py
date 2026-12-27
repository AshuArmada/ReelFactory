"""Compatibility alias; see ``reelfactory.jobs.calendar_queue``."""
import sys

from .jobs import calendar_queue as _module

sys.modules[__name__] = _module
