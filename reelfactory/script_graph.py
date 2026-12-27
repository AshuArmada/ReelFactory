import sys
from .workflows import script_graph as _module
sys.modules[__name__] = _module
