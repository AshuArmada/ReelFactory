import sys
from .providers.research import research as _module
sys.modules[__name__] = _module
