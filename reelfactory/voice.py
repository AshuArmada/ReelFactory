"""Compatibility alias; see ``reelfactory.providers.tts.voice``."""
import sys

from .providers.tts import voice as _module

sys.modules[__name__] = _module
