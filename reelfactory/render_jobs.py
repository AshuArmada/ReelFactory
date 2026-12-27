"""Compatibility alias; see ``reelfactory.jobs.render_jobs``."""
import sys

from .jobs import render_jobs as _module

sys.modules[__name__] = _module
