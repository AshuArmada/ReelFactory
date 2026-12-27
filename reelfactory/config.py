"""Compatibility alias; see ``reelfactory.domain.models``."""
import sys

from .domain import models as _module

sys.modules[__name__] = _module
