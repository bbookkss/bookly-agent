from datetime import date

import pytest

from bookly.state import ConversationState
from bookly.store import Store
from bookly.tools import ToolContext

TODAY = date(2026, 12, 2)
MAYA = "maya.chen@example.com"
JORDAN = "jordan.patel@example.com"


@pytest.fixture
def store() -> Store:
    return Store.load()


@pytest.fixture
def ctx(store) -> ToolContext:
    c = ToolContext(store=store, state=ConversationState(), today=TODAY)
    c.state.begin_turn()
    return c
