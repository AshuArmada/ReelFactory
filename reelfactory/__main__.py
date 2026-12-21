import sys

from . import paths
from .cli import main

argv = None if len(sys.argv) > 1 or not paths.is_frozen() else ["desktop"]
sys.exit(main(argv))
