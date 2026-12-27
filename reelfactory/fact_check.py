import sys
from .domain import fact_check as _module
sys.modules[__name__] = _module
