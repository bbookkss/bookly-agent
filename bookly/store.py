"""Mock order database. Each conversation gets its own copy so actions in one demo don't leak into the next."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from bookly.config import DATA_PATH


class Store:
    def __init__(self, data: dict):
        self._customers = {c["email"]: c for c in data["customers"]}
        self._orders = {o["order_id"]: o for o in data["orders"]}

    @classmethod
    def load(cls, path: Path = DATA_PATH) -> "Store":
        return cls(copy.deepcopy(json.loads(path.read_text())))

    def customer(self, email: str) -> dict | None:
        return self._customers.get(email)

    def order(self, order_id: str) -> dict | None:
        return self._orders.get(order_id)

    def orders_for(self, email: str) -> list[dict]:
        rows = [o for o in self._orders.values() if o["email"] == email]
        return sorted(rows, key=lambda o: o["placed_at"], reverse=True)
