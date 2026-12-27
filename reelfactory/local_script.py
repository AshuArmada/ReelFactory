"""Compatibility alias; see ``reelfactory.scripting.local_script``."""
import sys

from .scripting import local_script as _module

sys.modules[__name__] = _module
