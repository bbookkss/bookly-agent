"""The mock data is consistent across systems, follows Bookly's own policies, and matches seed.sql."""

from collections import Counter

import pytest

from bookly import seed
from bookly.policy import SETTINGS, line_total_cents
from bookly.store import Store

DATA = seed.load()
ORDERS = {o["order_id"]: o for o in DATA["orders"]["orders"]}
CUSTOMERS = {c["customer_id"]: c for c in DATA["accounts"]["customers"]}
SHIPMENTS = {s["shipment_id"]: s for s in DATA["shipping"]["shipments"]}
FREE_SHIPPING_CENTS = 3500
SHIPPING_CENTS = 499


def items(order_id):
    return [i for i in DATA["orders"]["order_items"] if i["order_id"] == order_id]


def test_seed_sql_is_up_to_date():
    assert seed.SEED_SQL_PATH.read_text() == seed.render_sql(DATA), (
        "seed.json changed; run: uv run python scripts/build_seed_sql.py"
    )


def test_ids_are_unique():
    for name, rows in seed.tables(DATA):
        key = next(iter(rows[0])) if rows else None
        if name in {"shipping.tracking_events", "orders.order_items", "returns.return_items", "accounts.email_history"}:
            continue
        ids = [r[key] for r in rows]
        assert len(ids) == len(set(ids)), name


def test_emails_live_only_in_accounts_and_are_normalized():
    emails = [c["email"] for c in CUSTOMERS.values()]
    assert len(emails) == len(set(emails))
    for e in emails + [h["email"] for h in DATA["accounts"]["email_history"]]:
        assert e == e.strip().lower()
    for system in ("shipping", "returns", "support"):
        for table, rows in DATA[system].items():
            assert all("email" not in r for r in rows), f"{system}.{table}"


def test_cross_system_references_line_up():
    """Not foreign keys in the database (separate vendors), so checked here."""
    for o in ORDERS.values():
        assert o["customer_id"] is None or o["customer_id"] in CUSTOMERS
        assert items(o["order_id"]), f"{o['order_id']} has no items"
    for h in DATA["accounts"]["email_history"]:
        assert h["customer_id"] in CUSTOMERS
    for s in SHIPMENTS.values():
        assert s["order_id"] in ORDERS
    for e in DATA["shipping"]["tracking_events"]:
        assert e["shipment_id"] in SHIPMENTS
    for r in DATA["returns"]["returns"]:
        assert ORDERS[r["order_id"]]["customer_id"] == r["customer_id"]
    for ri in DATA["returns"]["return_items"]:
        assert any(i["sku"] == ri["sku"] for i in items(ri["order_id"]))
    for t in DATA["support"]["tickets"]:
        assert t["customer_id"] is None or t["customer_id"] in CUSTOMERS
        if t["order_id"]:
            assert ORDERS[t["order_id"]]["customer_id"] == t["customer_id"]
    for p in DATA["orders"]["payments"] + DATA["orders"]["refunds"]:
        assert p["order_id"] in ORDERS


def test_every_shipped_order_has_one_shipment_and_unshipped_ones_have_none():
    per_order = Counter(s["order_id"] for s in SHIPMENTS.values())
    for oid, o in ORDERS.items():
        expected = 0 if o["status"] in {"processing", "cancelled"} else 1
        assert per_order[oid] == expected, oid


def test_order_status_matches_its_shipment():
    for s in SHIPMENTS.values():
        order = ORDERS[s["order_id"]]
        assert (order["status"] == "delivered") == (s["status"] == "delivered") == (s["delivered_at"] is not None)


def test_tracking_events_are_in_order_and_end_in_delivered_only_when_delivered():
    for sid, s in SHIPMENTS.items():
        events = [e for e in DATA["shipping"]["tracking_events"] if e["shipment_id"] == sid]
        assert events, sid
        times = [e["occurred_at"] for e in events]
        assert times == sorted(times)
        assert (events[-1]["code"] == "delivered") == (s["status"] == "delivered")
        assert times[0][:10] >= s["shipped_at"]


def test_shipping_charge_follows_the_published_free_shipping_rule():
    for oid, o in ORDERS.items():
        subtotal = sum(line_total_cents(i) for i in items(oid))
        expected = 0 if subtotal >= FREE_SHIPPING_CENTS else SHIPPING_CENTS
        assert o["shipping_cents"] == expected, oid


def test_payments_match_order_totals():
    for p in DATA["orders"]["payments"]:
        subtotal = sum(line_total_cents(i) for i in items(p["order_id"]))
        assert p["amount_cents"] == subtotal + ORDERS[p["order_id"]]["shipping_cents"], p["payment_id"]


def test_returned_items_were_returnable_and_refunded_at_item_price():
    for r in DATA["returns"]["returns"]:
        for ri in [x for x in DATA["returns"]["return_items"] if x["return_id"] == r["return_id"]]:
            item = next(i for i in items(ri["order_id"]) if i["sku"] == ri["sku"])
            assert item["format"] not in SETTINGS.non_returnable_formats
        refund = next(f for f in DATA["orders"]["refunds"] if f["source_id"] == r["return_id"])
        returned = [x for x in DATA["returns"]["return_items"] if x["return_id"] == r["return_id"]]
        assert refund["amount_cents"] == sum(
            line_total_cents(next(i for i in items(x["order_id"]) if i["sku"] == x["sku"])) for x in returned
        )


# --- the joined view the tools see ------------------------------------------


@pytest.fixture
def store():
    return Store.load()


def test_customer_lookup_ignores_case_and_spaces(store):
    assert store.customer("  Maya.Chen@Example.COM ")["customer_id"] == "CUS-001"
    assert store.customer("maya.chen@exmaple.com") is None


def test_old_email_finds_the_account_but_only_through_history(store):
    assert store.customer("samr@example.net") is None
    assert store.customer_by_any_email("SAMR@example.net")["customer_id"] == "CUS-004"


def test_order_view_shows_current_email_and_purchase_email(store):
    old = store.order("BK-4001")
    assert old["email"] == "sam.rivera@example.com" and old["email_at_purchase"] == "samr@example.net"


def test_guest_order_has_no_account(store):
    guest = store.order("BK-7001")
    assert guest["customer_id"] is None and guest["email"] == "lee.morgan@example.com"
    assert store.customer("lee.morgan@example.com") is None


def test_two_accounts_for_one_person_stay_separate(store):
    personal = [o["order_id"] for o in store.orders_for("priya.nair@example.com")]
    work = [o["order_id"] for o in store.orders_for("priya@example.org")]
    assert personal == ["BK-5001"] and work == ["BK-6001"]


def test_already_returned_item_carries_its_return_id(store):
    by_sku = {i["sku"]: i for i in store.order("BK-5001")["items"]}
    assert by_sku["HC-WLD-15"]["return_id"] == "RMA-5001-1"
    assert "return_id" not in by_sku["EB-SPR-16"]


def test_unshipped_order_has_no_tracking(store):
    o = store.order("BK-1004")
    assert o["carrier"] is None and o["tracking_number"] is None and o["estimated_delivery"] is None
