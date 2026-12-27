"""Compatibility alias; see ``reelfactory.providers.tts.elevenlabs``."""
import sys

from .providers.tts import elevenlabs as _module

sys.modules[__name__] = _module
