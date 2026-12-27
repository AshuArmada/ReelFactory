"""Compatibility alias; see ``reelfactory.scripting.template_writer``."""
import sys

from .scripting import template_writer as _module

sys.modules[__name__] = _module
