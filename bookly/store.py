"""Local backend: reads the five systems from bookly/data/seed.json and joins them in memory.

The agent's tools see one combined order view (order + items + shipment + returns). Each
conversation gets its own copy so actions in one demo don't leak into the next. The Supabase
backend will expose the same methods through the Bookly API.
"""

from __future__ import annotations

import copy
from pathlib import Path

from bookly import seed
from bookly.config import DATA_PATH


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


class Store:
    def __init__(self, data: dict):
        accounts = data["accounts"]
        self._customers = {c["customer_id"]: c for c in accounts["customers"]}
        self._by_email = {c["email"]: c["customer_id"] for c in accounts["customers"]}
        self._email_history = accounts["email_history"]

        shipments = {s["order_id"]: s for s in data["shipping"]["shipments"]}
        returned = {(ri["order_id"], ri["sku"]): ri["return_id"] for ri in data["returns"]["return_items"]}
        items_by_order: dict[str, list[dict]] = {}
        for item in data["orders"]["order_items"]:
            row = {k: v for k, v in item.items() if k != "order_id"}
            if (item["order_id"], item["sku"]) in returned:
                row["return_id"] = returned[(item["order_id"], item["sku"])]
            items_by_order.setdefault(item["order_id"], []).append(row)

        self._orders = {}
        for o in data["orders"]["orders"]:
            ship = shipments.get(o["order_id"], {})
            customer = self._customers.get(o["customer_id"])
            self._orders[o["order_id"]] = {
                "order_id": o["order_id"],
                "customer_id": o["customer_id"],
                # The account's current email, or the guest's checkout email.
                "email": customer["email"] if customer else o["email_at_purchase"],
                "email_at_purchase": o["email_at_purchase"],
                "status": o["status"],
                "placed_at": o["placed_at"],
                "shipped_at": ship.get("shipped_at"),
                "estimated_delivery": ship.get("estimated_delivery"),
                "delivered_at": ship.get("delivered_at"),
                "carrier": ship.get("carrier"),
                "tracking_number": ship.get("tracking_number"),
                "items": items_by_order.get(o["order_id"], []),
                "shipping_cents": o["shipping_cents"],
            }

    @classmethod
    def load(cls, path: Path = DATA_PATH) -> "Store":
        return cls(copy.deepcopy(seed.load(path)))

    def customer(self, email: str) -> dict | None:
        """Look up an account by its current email (case and spacing ignored)."""
        customer_id = self._by_email.get(normalize_email(email))
        return self._customers.get(customer_id) if customer_id else None

    def customer_by_any_email(self, email: str) -> dict | None:
        """Look up an account by a current or past email."""
        email = normalize_email(email)
        for row in self._email_history:
            if row["email"] == email:
                return self._customers[row["customer_id"]]
        return self.customer(email)

    def order(self, order_id: str) -> dict | None:
        return self._orders.get(order_id)

    def orders_for(self, email: str) -> list[dict]:
        rows = [o for o in self._orders.values() if o["email"] == normalize_email(email)]
        return sorted(rows, key=lambda o: o["placed_at"], reverse=True)
