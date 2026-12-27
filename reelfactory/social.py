"""Compatibility alias; see ``reelfactory.providers.social.social``."""
import sys

from .providers.social import social as _module

sys.modules[__name__] = _module
