"""Compatibility alias; see ``reelfactory.observability.redaction``."""
import sys

from .observability import redaction as _module

sys.modules[__name__] = _module
