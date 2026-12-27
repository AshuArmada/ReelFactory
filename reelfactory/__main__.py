import sys

from reelfactory.cli import main
from reelfactory.runtime import paths

argv = None if len(sys.argv) > 1 or not paths.is_frozen() else ["desktop"]
sys.exit(main(argv))
