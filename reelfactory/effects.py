"""Compatibility alias; see ``reelfactory.domain.effects``."""
import sys

from .domain import effects as _module

sys.modules[__name__] = _module
