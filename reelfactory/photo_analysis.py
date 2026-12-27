import sys
from .providers.vision import photo_analysis as _module
sys.modules[__name__] = _module
