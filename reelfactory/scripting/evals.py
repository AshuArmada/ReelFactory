import sys
from ..observability import evals as _module
sys.modules[__name__] = _module
