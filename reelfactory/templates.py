"""Compatibility alias; see ``reelfactory.domain.templates``."""
import sys

from .domain import templates as _module

sys.modules[__name__] = _module
