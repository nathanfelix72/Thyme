#!/usr/bin/env python3
"""Backfill the Thyme library's instructions from each recipe's own page. Run by hand:

    cd backend
    ../.venv/bin/python scripts/backfill_catalog_instructions.py --dry-run --limit 5   # look first
    ../.venv/bin/python scripts/backfill_catalog_instructions.py                       # the real run (~10 minutes)

Results go to backend/data/catalog_instructions.json, which is gitignored. See
app/modules/recipes/catalog_instructions.py for what it does and how politely.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.modules.recipes.catalog_instructions import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
