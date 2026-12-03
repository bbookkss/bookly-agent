from datetime import date

import pytest

from bookly.backend.local import LocalBackend
from bookly.client import BooklyClient
from bookly.state import ConversationState
from bookly.tools import ToolContext, _load_order

TODAY = date(2026, 12, 2)
MAYA = "maya.chen@example.com"
JORDAN = "jordan.patel@example.com"


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """Tests never touch Supabase or a running API, even if the shell has those variables set."""
    for var in ("BOOKLY_DATABASE_URL", "BOOKLY_API_URL", "BOOKLY_API_KEY"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def backend() -> LocalBackend:
    return LocalBackend.from_seed()


@pytest.fixture
def api(backend) -> BooklyClient:
    return BooklyClient.in_process(backend)


@pytest.fixture
def ctx(api) -> ToolContext:
    c = ToolContext(api=api, state=ConversationState(), today=TODAY)
    c.state.begin_turn()
    return c


class Orders:
    """Read an order the way the tools see it (orders + shipping + returns), through the API."""

    def __init__(self, api: BooklyClient):
        self.api = api

    def order(self, order_id: str) -> dict | None:
        return _load_order(ToolContext(api=self.api, state=ConversationState(), today=TODAY), order_id)


@pytest.fixture
def store(api) -> Orders:
    return Orders(api)
