"""Compatibility alias for the package's growth API."""
import sys

from .. import growth as _module

sys.modules[__name__] = _module
