"""The five systems held in memory, loaded from bookly/data/seed.json.

Each instance is a private copy, so a test or a demo conversation can create returns and cancel
orders without affecting anyone else. PostgresBackend implements the same methods with SQL; the
contract tests in tests/test_backend.py run against both.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

from bookly import config, seed
from bookly.errors import ApiError, conflict, not_found


def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


def _order_num(order_id: str) -> str:
    return order_id.removeprefix("BK-")


class LocalBackend:
    def __init__(self, data: dict):
        self.d = data

    @classmethod
    def from_seed(cls) -> "LocalBackend":
        return cls(copy.deepcopy(seed.load()))

    # --- accounts -------------------------------------------------------

    def lookup_customer(self, email: str) -> dict | None:
        email = _norm_email(email)
        for c in self.d["accounts"]["customers"]:
            if c["email"] == email:
                return {**_public(c), "matched_on": "current_email"}
        for h in self.d["accounts"]["email_history"]:
            if h["email"] == email:
                c = self._customer(h["customer_id"])
                if c and c["email"] != email:
                    return {**_public(c), "matched_on": "previous_email"}
        return None

    def get_customer(self, customer_id: str) -> dict | None:
        c = self._customer(customer_id)
        return _public(c) if c else None

    def create_password_reset(self, customer_id: str) -> dict:
        if not self._customer(customer_id):
            raise not_found("CUSTOMER_NOT_FOUND", f"No customer {customer_id}.")
        resets = self.d["accounts"]["password_resets"]
        row = {
            "reset_id": f"RST-{len(resets) + 1}",
            "customer_id": customer_id,
            "requested_at": _now(),
            "expires_at": _now(minutes=60),
            "used_at": None,
        }
        resets.append(row)
        return {"reset_id": row["reset_id"], "expires_at": row["expires_at"]}

    # --- orders ---------------------------------------------------------

    def list_orders(self, customer_id: str) -> list[dict]:
        rows = [o for o in self.d["orders"]["orders"] if o["customer_id"] == customer_id]
        rows.sort(key=lambda o: (o["placed_at"], o["order_id"]), reverse=True)
        out = []
        for o in rows:
            items = self._items(o["order_id"])
            out.append({
                **_order_fields(o),
                "items": items,
                "total_cents": sum(i["qty"] * i["unit_price_cents"] for i in items) + o["shipping_cents"],
            })
        return out

    def get_order(self, order_id: str) -> dict | None:
        o = self._order(order_id)
        if o is None:
            return None
        payment = next((p for p in self.d["orders"]["payments"] if p["order_id"] == order_id), None)
        return {
            **_order_fields(o),
            "customer_id": o["customer_id"],
            "email_at_purchase": o["email_at_purchase"],
            "items": self._items(order_id),
            "payment": {k: payment[k] for k in ("method", "last4", "amount_cents", "status")} if payment else None,
            "refunds": [
                {k: r[k] for k in ("refund_id", "source", "source_id", "amount_cents", "status", "created_at")}
                for r in self.d["orders"]["refunds"] if r["order_id"] == order_id
            ],
        }

    def cancel_order(self, order_id: str, reason: str) -> dict:
        o = self._order(order_id)
        if o is None:
            raise not_found("ORDER_NOT_FOUND", f"No order {order_id}.")
        if o["status"] != "processing":
            raise conflict("NOT_CANCELLABLE", f"Order {order_id} is {o['status']}; only processing orders can be cancelled.")
        o["status"] = "cancelled"
        amount = sum(i["qty"] * i["unit_price_cents"] for i in self._items(order_id)) + o["shipping_cents"]
        for p in self.d["orders"]["payments"]:
            if p["order_id"] == order_id and p["status"] == "authorized":
                p["status"] = "voided"
        refunds = self.d["orders"]["refunds"]
        refund = {
            "refund_id": f"REF-{_order_num(order_id)}-{sum(r['order_id'] == order_id for r in refunds) + 1}",
            "order_id": order_id,
            "source": "cancellation",
            "source_id": None,
            "amount_cents": amount,
            "status": "pending",
            "created_at": config.today().isoformat(),
        }
        refunds.append(refund)
        return {
            "order_id": order_id,
            "status": "cancelled",
            "refund": {k: refund[k] for k in ("refund_id", "amount_cents", "status")},
        }

    def apply_promotion(self, order_id: str, code: str, amount_cents: int) -> dict:
        o = self._order(order_id)
        if o is None:
            raise not_found("ORDER_NOT_FOUND", f"No order {order_id}.")
        refunds = self.d["orders"]["refunds"]
        _check_promotion_request(o, self._items(order_id), amount_cents,
                                 any(r["order_id"] == order_id and r["source"] == "promotion" for r in refunds))
        refund = {
            "refund_id": f"REF-{_order_num(order_id)}-{sum(r['order_id'] == order_id for r in refunds) + 1}",
            "order_id": order_id, "source": "promotion", "source_id": code, "amount_cents": amount_cents,
            "status": "pending", "created_at": config.today().isoformat(),
        }
        refunds.append(refund)
        return {"order_id": order_id, "code": code, "refund": {k: refund[k] for k in ("refund_id", "amount_cents", "status")}}

    # --- shipping -------------------------------------------------------

    def get_shipment(self, order_id: str) -> dict | None:
        s = next((s for s in self.d["shipping"]["shipments"] if s["order_id"] == order_id), None)
        if s is None:
            return None
        events = [
            {k: e[k] for k in ("occurred_at", "code", "location", "description")}
            for e in self.d["shipping"]["tracking_events"] if e["shipment_id"] == s["shipment_id"]
        ]
        events.sort(key=lambda e: e["occurred_at"], reverse=True)
        return {**{k: v for k, v in s.items() if k != "order_id"}, "events": events}

    def confirm_postal(self, order_id: str, postal_code: str) -> dict:
        row = next((d for d in self.d["shipping"]["destinations"] if d["order_id"] == order_id), None)
        if row is None:
            raise not_found("DESTINATION_NOT_FOUND", f"No shipping ZIP on file for {order_id}.")
        digits = "".join(ch for ch in (postal_code or "") if ch.isdigit())
        return {"match": len(digits) >= 5 and digits[:5] == row["postal_code"]}

    # --- returns --------------------------------------------------------

    def list_returns(self, order_id: str) -> list[dict]:
        out = []
        for r in self.d["returns"]["returns"]:
            if r["order_id"] == order_id:
                items = sorted(({"sku": i["sku"], "qty": i["qty"]} for i in self.d["returns"]["return_items"]
                                if i["return_id"] == r["return_id"]), key=lambda i: i["sku"])
                out.append({k: r[k] for k in ("return_id", "status", "reason", "created_at", "received_at")} | {"items": items})
        return sorted(out, key=lambda r: r["return_id"])

    def get_return(self, return_id: str) -> dict | None:
        r = next((r for r in self.d["returns"]["returns"] if r["return_id"] == return_id), None)
        if r is None:
            return None
        items = sorted(
            ({"sku": i["sku"], "qty": i["qty"]} for i in self.d["returns"]["return_items"] if i["return_id"] == return_id),
            key=lambda i: i["sku"],
        )
        return {
            "return_id": r["return_id"],
            "order_id": r["order_id"],
            "status": r["status"],
            "reason": r["reason"],
            "created_at": r["created_at"],
            "received_at": r["received_at"],
            "items": items,
        }

    def create_return(self, order_id: str, skus: list[str], reason: str) -> dict:
        o = self._order(order_id)
        if o is None:
            raise not_found("ORDER_NOT_FOUND", f"No order {order_id}.")
        items = {i["sku"]: i for i in self._items(order_id)}
        _check_return_request(o, items, skus, self._returned_skus(order_id))
        returns = self.d["returns"]["returns"]
        return_id = f"RMA-{_order_num(order_id)}-{sum(r['order_id'] == order_id for r in returns) + 1}"
        returns.append({
            "return_id": return_id, "order_id": order_id, "customer_id": o["customer_id"],
            "status": "authorized", "reason": reason, "created_at": config.today().isoformat(), "received_at": None,
        })
        for sku in skus:
            self.d["returns"]["return_items"].append(
                {"return_id": return_id, "order_id": order_id, "sku": sku, "qty": items[sku]["qty"]}
            )
        return {
            "return_id": return_id,
            "status": "authorized",
            "refund_cents": sum(items[s]["qty"] * items[s]["unit_price_cents"] for s in skus),
            "items": [{"sku": s, "qty": items[s]["qty"]} for s in skus],
        }

    # --- support --------------------------------------------------------

    def list_tickets(self, customer_id: str) -> list[dict]:
        rows = [t for t in self.d["support"]["tickets"] if t["customer_id"] == customer_id]
        return [_ticket(t) for t in sorted(rows, key=lambda t: t["created_at"], reverse=True)]

    def create_ticket(self, customer_id: str | None, order_id: str | None, priority: str,
                      subject: str, summary: str, status: str = "open") -> dict:
        tickets = self.d["support"]["tickets"]
        if customer_id and order_id and status != "closed":
            for t in tickets:
                if t["customer_id"] == customer_id and t["order_id"] == order_id and t["status"] == "open":
                    t["summary"] += f"\n[{config.today().isoformat()}] {summary}"
                    if priority == "high":
                        t["priority"] = "high"
                    return {"ticket_id": t["ticket_id"], "status": t["status"], "existing": True}
        ticket_id = f"ESC-{max(int(t['ticket_id'].split('-')[1]) for t in tickets) + 1 if tickets else 1001}"
        tickets.append({
            "ticket_id": ticket_id, "customer_id": customer_id, "order_id": order_id, "channel": "agent_handoff",
            "status": status if status in ("open", "closed") else "open",
            "priority": priority, "created_at": config.today().isoformat(),
            "subject": subject, "summary": summary,
        })
        return {"ticket_id": ticket_id, "status": tickets[-1]["status"], "existing": False}

    def log_conversation(self, customer_id: str | None, outcome: str | None,
                         transcript: list, trace: list) -> dict:
        convs = self.d["support"]["conversations"]
        conversation_id = f"CNV-{len(convs) + 1}"
        convs.append({"conversation_id": conversation_id, "customer_id": customer_id, "started_at": _now(),
                      "outcome": outcome, "transcript": transcript, "trace": trace})
        return {"conversation_id": conversation_id}

    # --- test and demo hooks (not exposed by the API) --------------------

    def set_order_status(self, order_id: str, status: str) -> None:
        self._order(order_id)["status"] = status

    def reset(self) -> None:
        self.d = copy.deepcopy(seed.load())

    # --- internals ------------------------------------------------------

    def _customer(self, customer_id: str | None) -> dict | None:
        return next((c for c in self.d["accounts"]["customers"] if c["customer_id"] == customer_id), None)

    def _order(self, order_id: str) -> dict | None:
        return next((o for o in self.d["orders"]["orders"] if o["order_id"] == order_id), None)

    def _items(self, order_id: str) -> list[dict]:
        return [{k: v for k, v in i.items() if k != "order_id"}
                for i in self.d["orders"]["order_items"] if i["order_id"] == order_id]

    def _returned_skus(self, order_id: str) -> set[str]:
        return {i["sku"] for i in self.d["returns"]["return_items"] if i["order_id"] == order_id}


# --- shared rules (also used by PostgresBackend) -----------------------------


def _check_return_request(order: dict, items: dict, skus: list[str], already_returned: set[str]) -> None:
    """Data-integrity rules any caller must respect. Support policy (30 days, ebooks) is the agent's job."""
    if not skus:
        raise ApiError(422, "NO_ITEMS", "Specify at least one SKU.")
    unknown = [s for s in skus if s not in items]
    if unknown:
        raise ApiError(422, "SKU_NOT_IN_ORDER", f"Not in order {order['order_id']}: {', '.join(unknown)}.")
    if order["status"] != "delivered":
        raise conflict("ORDER_NOT_DELIVERED", f"Order {order['order_id']} is {order['status']}.")
    again = [s for s in skus if s in already_returned]
    if again:
        raise conflict("ITEM_ALREADY_RETURNED", f"Already returned: {', '.join(again)}.")


def _check_promotion_request(order: dict, items: list[dict], amount_cents: int, already: bool) -> None:
    """Data integrity only: one promotion per order, never more than the books cost. Whether the
    promotion applies at all (dates, minimum, code) is the agent's policy layer."""
    if already:
        raise conflict("PROMO_ALREADY_APPLIED", f"Order {order['order_id']} already has a promotion.")
    if order["status"] == "cancelled":
        raise conflict("ORDER_CANCELLED", f"Order {order['order_id']} was cancelled.")
    subtotal = sum(i["qty"] * i["unit_price_cents"] for i in items)
    if not 0 < amount_cents <= subtotal:
        raise ApiError(422, "INVALID_AMOUNT", f"Discount must be between 1 cent and the order subtotal ({subtotal} cents).")


def _public(c: dict) -> dict:
    return {k: c[k] for k in ("customer_id", "name", "email", "status", "created_at")}


def _order_fields(o: dict) -> dict:
    return {k: o[k] for k in ("order_id", "status", "placed_at", "shipping_cents")}


def _ticket(t: dict) -> dict:
    return {k: t[k] for k in ("ticket_id", "order_id", "status", "priority", "created_at", "subject", "summary")}


def _now(minutes: int = 0) -> str:
    t = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")
