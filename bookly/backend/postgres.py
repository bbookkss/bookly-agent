"""The five systems in Supabase Postgres. Same methods and return shapes as LocalBackend.

Every query is a fixed SQL string with %s placeholders: callers choose values, never SQL.
"""

from __future__ import annotations

import atexit
from datetime import date, datetime, timezone

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from bookly import config
from bookly.backend.local import _check_promotion_request, _check_return_request
from bookly.errors import conflict, not_found

CUSTOMER_COLS = "customer_id, name, email, status, created_at"
TICKET_COLS = "ticket_id, order_id, status, priority, created_at, subject, summary"


def _clean(value):
    """Postgres dates and timestamps → the same ISO strings the local backend uses."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


class PostgresBackend:
    def __init__(self, url: str):
        # Session pooler connections; a small pool keeps each tool call to one round trip per query.
        # reconnect_timeout: give up instead of retrying forever. A wrong password retried in a loop
        # trips Supabase's lockout for failed logins.
        self.pool = ConnectionPool(
            url, min_size=1, max_size=4, kwargs={"row_factory": dict_row},
            open=False, timeout=15, reconnect_timeout=20,
        )
        try:
            self.pool.open(wait=True, timeout=15)  # fail at startup, not on the first customer message
        except Exception:
            self.pool.close()
            raise
        atexit.register(self.close)

    def _one(self, sql: str, *params) -> dict | None:
        with self.pool.connection() as conn:
            return _clean(conn.execute(sql, params).fetchone())

    def _all(self, sql: str, *params) -> list[dict]:
        with self.pool.connection() as conn:
            return _clean(conn.execute(sql, params).fetchall())

    # --- accounts -------------------------------------------------------

    def lookup_customer(self, email: str) -> dict | None:
        email = (email or "").strip().lower()
        row = self._one(f"select {CUSTOMER_COLS} from accounts.customers where email = %s", email)
        if row:
            return {**row, "matched_on": "current_email"}
        row = self._one(
            f"""select {", ".join("c." + c.strip() for c in CUSTOMER_COLS.split(","))}
                from accounts.email_history h join accounts.customers c using (customer_id)
                where h.email = %s and c.email <> %s""",
            email, email,
        )
        return {**row, "matched_on": "previous_email"} if row else None

    def get_customer(self, customer_id: str) -> dict | None:
        return self._one(f"select {CUSTOMER_COLS} from accounts.customers where customer_id = %s", customer_id)

    def create_password_reset(self, customer_id: str) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            if not conn.execute("select 1 from accounts.customers where customer_id = %s", (customer_id,)).fetchone():
                raise not_found("CUSTOMER_NOT_FOUND", f"No customer {customer_id}.")
            n = conn.execute("select count(*) as n from accounts.password_resets").fetchone()["n"]
            row = conn.execute(
                """insert into accounts.password_resets (reset_id, customer_id, expires_at)
                   values (%s, %s, now() + interval '60 minutes') returning reset_id, expires_at""",
                (f"RST-{n + 1}", customer_id),
            ).fetchone()
        return _clean(row)

    # --- orders ---------------------------------------------------------

    def _items(self, conn, order_id: str) -> list[dict]:
        return conn.execute(
            """select sku, title, format, qty, unit_price_cents from orders.order_items
               where order_id = %s order by ctid""",
            (order_id,),
        ).fetchall()

    def list_orders(self, customer_id: str) -> list[dict]:
        with self.pool.connection() as conn:
            orders = conn.execute(
                """select order_id, status, placed_at, shipping_cents from orders.orders
                   where customer_id = %s order by placed_at desc, order_id desc""",
                (customer_id,),
            ).fetchall()
            out = []
            for o in orders:
                items = self._items(conn, o["order_id"])
                total = sum(i["qty"] * i["unit_price_cents"] for i in items) + o["shipping_cents"]
                out.append({**o, "items": items, "total_cents": total})
        return _clean(out)

    def get_order(self, order_id: str) -> dict | None:
        with self.pool.connection() as conn:
            o = conn.execute(
                """select order_id, status, placed_at, shipping_cents, customer_id, email_at_purchase
                   from orders.orders where order_id = %s""",
                (order_id,),
            ).fetchone()
            if o is None:
                return None
            o["items"] = self._items(conn, order_id)
            o["payment"] = conn.execute(
                "select method, last4, amount_cents, status from orders.payments where order_id = %s", (order_id,)
            ).fetchone()
            o["refunds"] = conn.execute(
                """select refund_id, source, source_id, amount_cents, status, created_at
                   from orders.refunds where order_id = %s order by refund_id""",
                (order_id,),
            ).fetchall()
        return _clean(o)

    def cancel_order(self, order_id: str, reason: str) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            # "for update" locks the row so two requests can't both cancel it.
            o = conn.execute(
                "select status, shipping_cents from orders.orders where order_id = %s for update", (order_id,)
            ).fetchone()
            if o is None:
                raise not_found("ORDER_NOT_FOUND", f"No order {order_id}.")
            if o["status"] != "processing":
                raise conflict("NOT_CANCELLABLE", f"Order {order_id} is {o['status']}; only processing orders can be cancelled.")
            amount = sum(i["qty"] * i["unit_price_cents"] for i in self._items(conn, order_id)) + o["shipping_cents"]
            conn.execute("update orders.orders set status = 'cancelled' where order_id = %s", (order_id,))
            conn.execute(
                "update orders.payments set status = 'voided' where order_id = %s and status = 'authorized'", (order_id,)
            )
            n = conn.execute("select count(*) as n from orders.refunds where order_id = %s", (order_id,)).fetchone()["n"]
            refund = conn.execute(
                """insert into orders.refunds (refund_id, order_id, source, amount_cents, status, created_at)
                   values (%s, %s, 'cancellation', %s, 'pending', %s)
                   returning refund_id, amount_cents, status""",
                (f"REF-{order_id.removeprefix('BK-')}-{n + 1}", order_id, amount, config.today()),
            ).fetchone()
        return {"order_id": order_id, "status": "cancelled", "refund": _clean(refund)}

    def apply_promotion(self, order_id: str, code: str, amount_cents: int) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            o = conn.execute(
                "select order_id, status from orders.orders where order_id = %s for update", (order_id,)
            ).fetchone()
            if o is None:
                raise not_found("ORDER_NOT_FOUND", f"No order {order_id}.")
            already = conn.execute(
                "select 1 from orders.refunds where order_id = %s and source = 'promotion'", (order_id,)
            ).fetchone() is not None
            _check_promotion_request(o, self._items(conn, order_id), amount_cents, already)
            n = conn.execute("select count(*) as n from orders.refunds where order_id = %s", (order_id,)).fetchone()["n"]
            refund = conn.execute(
                """insert into orders.refunds (refund_id, order_id, source, source_id, amount_cents, status, created_at)
                   values (%s, %s, 'promotion', %s, %s, 'pending', %s)
                   returning refund_id, amount_cents, status""",
                (f"REF-{order_id.removeprefix('BK-')}-{n + 1}", order_id, code, amount_cents, config.today()),
            ).fetchone()
        return {"order_id": order_id, "code": code, "refund": _clean(refund)}

    # --- shipping -------------------------------------------------------

    def get_shipment(self, order_id: str) -> dict | None:
        with self.pool.connection() as conn:
            s = conn.execute(
                """select shipment_id, carrier, tracking_number, status, shipped_at, estimated_delivery, delivered_at
                   from shipping.shipments where order_id = %s""",
                (order_id,),
            ).fetchone()
            if s is None:
                return None
            s["events"] = conn.execute(
                """select occurred_at, code, location, description from shipping.tracking_events
                   where shipment_id = %s order by occurred_at desc""",
                (s["shipment_id"],),
            ).fetchall()
        return _clean(s)

    def confirm_postal(self, order_id: str, postal_code: str) -> dict:
        with self.pool.connection() as conn:
            row = conn.execute(
                "select postal_code from shipping.destinations where order_id = %s", (order_id,)
            ).fetchone()
        if row is None:
            raise not_found("DESTINATION_NOT_FOUND", f"No shipping ZIP on file for {order_id}.")
        digits = "".join(ch for ch in (postal_code or "") if ch.isdigit())
        return {"match": len(digits) >= 5 and digits[:5] == row["postal_code"]}

    # --- returns --------------------------------------------------------

    def list_returns(self, order_id: str) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                """select return_id, status, reason, created_at, received_at from returns.returns
                   where order_id = %s order by return_id""",
                (order_id,),
            ).fetchall()
            for r in rows:
                r["items"] = conn.execute(
                    "select sku, qty from returns.return_items where return_id = %s order by sku", (r["return_id"],)
                ).fetchall()
        return _clean(rows)

    def get_return(self, return_id: str) -> dict | None:
        with self.pool.connection() as conn:
            r = conn.execute(
                """select return_id, order_id, status, reason, created_at, received_at
                   from returns.returns where return_id = %s""",
                (return_id,),
            ).fetchone()
            if r is None:
                return None
            r["items"] = conn.execute(
                "select sku, qty from returns.return_items where return_id = %s order by sku", (return_id,)
            ).fetchall()
        return _clean(r)

    def create_return(self, order_id: str, skus: list[str], reason: str) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            o = conn.execute(
                "select order_id, customer_id, status from orders.orders where order_id = %s for update", (order_id,)
            ).fetchone()
            if o is None:
                raise not_found("ORDER_NOT_FOUND", f"No order {order_id}.")
            items = {i["sku"]: i for i in self._items(conn, order_id)}
            returned = {r["sku"] for r in conn.execute(
                "select sku from returns.return_items where order_id = %s", (order_id,)).fetchall()}
            _check_return_request(o, items, skus, returned)
            n = conn.execute("select count(*) as n from returns.returns where order_id = %s", (order_id,)).fetchone()["n"]
            return_id = f"RMA-{order_id.removeprefix('BK-')}-{n + 1}"
            conn.execute(
                """insert into returns.returns (return_id, order_id, customer_id, status, reason, created_at)
                   values (%s, %s, %s, 'authorized', %s, %s)""",
                (return_id, order_id, o["customer_id"], reason, config.today()),
            )
            for sku in skus:
                conn.execute(
                    "insert into returns.return_items (return_id, order_id, sku, qty) values (%s, %s, %s, %s)",
                    (return_id, order_id, sku, items[sku]["qty"]),
                )
        return {
            "return_id": return_id,
            "status": "authorized",
            "refund_cents": sum(items[s]["qty"] * items[s]["unit_price_cents"] for s in skus),
            "items": [{"sku": s, "qty": items[s]["qty"]} for s in skus],
        }

    # --- support --------------------------------------------------------

    def list_tickets(self, customer_id: str) -> list[dict]:
        return self._all(
            f"select {TICKET_COLS} from support.tickets where customer_id = %s order by created_at desc", customer_id
        )

    def create_ticket(self, customer_id: str | None, order_id: str | None, priority: str,
                      subject: str, summary: str, status: str = "open") -> dict:
        status = status if status in ("open", "closed") else "open"
        with self.pool.connection() as conn, conn.transaction():
            if customer_id and order_id and status != "closed":
                existing = conn.execute(
                    """select ticket_id, status from support.tickets
                       where customer_id = %s and order_id = %s and status = 'open' for update""",
                    (customer_id, order_id),
                ).fetchone()
                if existing:
                    conn.execute(
                        """update support.tickets
                           set summary = summary || %s,
                               priority = case when %s = 'high' then 'high' else priority end
                           where ticket_id = %s""",
                        (f"\n[{config.today().isoformat()}] {summary}", priority, existing["ticket_id"]),
                    )
                    return {**existing, "existing": True}
            conn.execute("lock table support.tickets in share row exclusive mode")
            top = conn.execute(
                "select max(split_part(ticket_id, '-', 2)::int) as n from support.tickets"
            ).fetchone()["n"]
            ticket_id = f"ESC-{(top or 1000) + 1}"
            conn.execute(
                """insert into support.tickets
                   (ticket_id, customer_id, order_id, channel, status, priority, created_at, subject, summary)
                   values (%s, %s, %s, 'agent_handoff', %s, %s, %s, %s, %s)""",
                (ticket_id, customer_id, order_id, status, priority, config.today(), subject, summary),
            )
        return {"ticket_id": ticket_id, "status": status, "existing": False}

    def log_conversation(self, customer_id: str | None, outcome: str | None,
                         transcript: list, trace: list) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("lock table support.conversations in share row exclusive mode")
            n = conn.execute("select count(*) as n from support.conversations").fetchone()["n"]
            row = conn.execute(
                """insert into support.conversations (conversation_id, customer_id, outcome, transcript, trace)
                   values (%s, %s, %s, %s, %s) returning conversation_id""",
                (f"CNV-{n + 1}", customer_id, outcome, Jsonb(transcript), Jsonb(trace)),
            ).fetchone()
        return row

    # --- test and demo hooks (not exposed by the API) --------------------

    def set_order_status(self, order_id: str, status: str) -> None:
        with self.pool.connection() as conn:
            conn.execute("update orders.orders set status = %s where order_id = %s", (status, order_id))

    def reset(self) -> None:
        """Reload the demo data (runs supabase/seed.sql)."""
        from bookly.seed import SEED_SQL_PATH

        with self.pool.connection() as conn:
            conn.execute(SEED_SQL_PATH.read_text())

    def close(self) -> None:
        if not self.pool.closed:
            self.pool.close()
