"""Compatibility alias; see ``reelfactory.jobs.product_sets``."""
import sys

from .jobs import product_sets as _module

sys.modules[__name__] = _module
