import sys
from .providers.video import frame_editor as _module
sys.modules[__name__] = _module
