import sys
from .pipeline import subtitles as _module
sys.modules[__name__] = _module
