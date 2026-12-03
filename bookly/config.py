"""Runtime configuration read from environment variables."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

PACKAGE_DIR = Path(__file__).parent
DATA_PATH = PACKAGE_DIR / "data" / "seed.json"
KNOWLEDGE_DIR = PACKAGE_DIR / "knowledge"
PROCEDURES_DIR = PACKAGE_DIR / "procedures"

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_TODAY = "2026-12-02"
DEFAULT_EFFORT = "medium"


def model_name() -> str:
    return os.environ.get("BOOKLY_MODEL", DEFAULT_MODEL)


def today() -> date:
    """The demo clock. Every date calculation goes through this so the demo is reproducible."""
    return date.fromisoformat(os.environ.get("BOOKLY_TODAY", DEFAULT_TODAY))


def effort() -> str:
    """How hard the model thinks before answering: low | medium | high | xhigh | max."""
    return os.environ.get("BOOKLY_EFFORT", DEFAULT_EFFORT)


def database_url() -> str | None:
    """Supabase Postgres connection string. Unset means the local JSON backend."""
    return os.environ.get("BOOKLY_DATABASE_URL") or None


def api_url() -> str | None:
    """Base URL of a running Bookly API. Unset means the agent runs the API in-process."""
    return os.environ.get("BOOKLY_API_URL") or None


def api_key() -> str | None:
    """Shared secret the agent sends to the Bookly API in X-Bookly-Key."""
    return os.environ.get("BOOKLY_API_KEY") or None


def load_dotenv(path: Path = PACKAGE_DIR.parent / ".env") -> None:
    """Minimal .env reader so there's no extra dependency. Real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
