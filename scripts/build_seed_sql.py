"""Regenerate supabase/seed.sql from bookly/data/seed.json.

    uv run python scripts/build_seed_sql.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bookly import seed  # noqa: E402

seed.SEED_SQL_PATH.write_text(seed.render_sql(seed.load()))
print(f"wrote {seed.SEED_SQL_PATH}")
