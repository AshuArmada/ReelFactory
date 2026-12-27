"""Compatibility alias; see ``reelfactory.providers.video.ai_video``."""
import sys

from .providers.video import ai_video as _module

sys.modules[__name__] = _module
