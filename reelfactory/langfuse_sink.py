import sys
from .observability import langfuse_sink as _module
sys.modules[__name__] = _module
