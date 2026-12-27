"""Compatibility alias; see ``reelfactory.pipeline.render``."""
import sys

from .pipeline import render as _module

sys.modules[__name__] = _module
