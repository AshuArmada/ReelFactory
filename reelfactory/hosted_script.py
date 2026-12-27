import sys
from .providers.llm import inception as _module
sys.modules[__name__] = _module
