"""Compatibility alias for atomic file and lock operations."""
import sys

from . import files as _module

# Keep the package identity so catalog and records resolve as sibling modules.
_module.__name__ = __name__
_module.__package__ = __package__
_module.__path__ = __path__
_module.__spec__ = __spec__
_module.__loader__ = __loader__
_module.files = _module
sys.modules[__name__] = _module
