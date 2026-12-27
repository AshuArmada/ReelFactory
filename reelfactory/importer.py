"""Compatibility alias; see ``reelfactory.storage.catalog``."""
import sys

from .storage import catalog as _module

sys.modules[__name__] = _module
