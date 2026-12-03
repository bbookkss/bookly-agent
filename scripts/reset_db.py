"""Reset the Supabase demo data to the seed (runs supabase/seed.sql). Safe to run any time.

    uv run python scripts/reset_db.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bookly import config  # noqa: E402

config.load_dotenv()
url = config.database_url()
if not url:
    sys.exit("BOOKLY_DATABASE_URL is not set in .env")

from bookly.backend.postgres import PostgresBackend  # noqa: E402

backend = PostgresBackend(url)
backend.reset()
backend.close()
print("Demo data reset.")
