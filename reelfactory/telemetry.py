import sys
from .observability import telemetry as _module
sys.modules[__name__] = _module
