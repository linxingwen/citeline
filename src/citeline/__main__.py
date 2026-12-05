"""Allow running `python -m citeline`."""

import sys

from citeline.cli import main

if __name__ == "__main__":
    sys.exit(main())
