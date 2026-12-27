"""Compatibility alias; see ``reelfactory.providers.video.frame_editor``."""
import sys

from .providers.video import frame_editor as _module

sys.modules[__name__] = _module
