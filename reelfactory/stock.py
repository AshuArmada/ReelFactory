"""Compatibility alias; see ``reelfactory.providers.stock.stock``."""
import sys

from .providers.stock import stock as _module

sys.modules[__name__] = _module
