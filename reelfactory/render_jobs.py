import sys
from .jobs import render_jobs as _module
sys.modules[__name__] = _module
