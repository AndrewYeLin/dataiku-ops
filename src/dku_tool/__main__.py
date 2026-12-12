"""Module entrypoint for `python -m dku_tool`."""

import sys

from dku_tool.cli import main

if __name__ == "__main__":
    sys.exit(main())
