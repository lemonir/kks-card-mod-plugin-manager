"""Allow running via `python -m card_mod_manager`."""
from __future__ import annotations

import sys

from .desktop import main

if __name__ == "__main__":
    sys.exit(main())
