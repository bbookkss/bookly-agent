"""Runtime configuration read from environment variables."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

PACKAGE_DIR = Path(__file__).parent
DATA_PATH = PACKAGE_DIR / "data" / "orders.json"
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
