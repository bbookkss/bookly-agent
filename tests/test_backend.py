"""The API contract, checked against both backends.

Always runs against the local data. To also run against Supabase (this RESETS the demo data):

    BOOKLY_TEST_DATABASE_URL="$BOOKLY_DATABASE_URL" uv run pytest tests/test_backend.py
"""

import os

import pytest

from bookly.backend.local import LocalBackend
from bookly.client import BooklyClient
from bookly.errors import ApiError

PG_URL = os.environ.get("BOOKLY_TEST_DATABASE_URL")


@pytest.fixture(scope="module")
def _pg():
    if not PG_URL:
        pytest.skip("set BOOKLY_TEST_DATABASE_URL to run against Supabase")
    from bookly.backend.postgres import PostgresBackend

    b = PostgresBackend(PG_URL)
    yield b
    b.reset()  # leave the demo data clean
    b.close()


@pytest.fixture(params=["local", "postgres"])
def client(request):
    if request.param == "local":
        return BooklyClient.in_process(LocalBackend.from_seed())
    pg = request.getfixturevalue("_pg")
    pg.reset()
    return BooklyClient.in_process(pg)


def code(fn, *args):
    with pytest.raises(ApiError) as e:
        fn(*args)
    return e.value.status, e.value.code


# --- accounts ----------------------------------------------------------------


def test_lookup_by_current_and_previous_email(client):
    assert client.lookup_customer(" Ben.Bookstaver@Example.com ")["matched_on"] == "current_email"
    sam = client.lookup_customer("samr@example.net")
    assert (sam["customer_id"], sam["matched_on"]) == ("CUS-004", "previous_email")
    assert client.lookup_customer("nobody@example.com") is None


def test_password_reset_records_a_row(client):
    r = client.create_password_reset("CUS-001")
    assert r["reset_id"].startswith("RST-") and r["expires_at"].endswith("Z")
    assert code(client.create_password_reset, "CUS-999") == (404, "CUSTOMER_NOT_FOUND")


# --- orders --------------------------------------------------------------------


def test_list_orders_newest_first_with_totals(client):
    orders = client.list_orders("CUS-001")
    assert [o["order_id"] for o in orders] == ["BK-1004", "BK-1001", "BK-1002", "BK-1003"]
    assert {o["order_id"]: o["total_cents"] for o in orders}["BK-1001"] == 3199
    assert client.list_orders("CUS-999") == []


def test_get_order_joins_items_payment_refunds(client):
    o = client.get_order("BK-5001")
    assert [i["sku"] for i in o["items"]] == ["HC-WLD-15", "EB-SPR-16"]
    assert o["payment"] == {"method": "visa", "last4": "7310", "amount_cents": 3998, "status": "captured"}
    assert o["refunds"][0]["source_id"] == "RMA-5001-1"
    assert client.get_order("BK-9999") is None


def test_cancel_processing_order_once(client):
    r = client.cancel_order("BK-1004", "mistake")
    assert r["refund"] == {"refund_id": "REF-1004-1", "amount_cents": 4500, "status": "pending"}
    o = client.get_order("BK-1004")
    assert o["status"] == "cancelled" and o["payment"]["status"] == "voided"
    assert code(client.cancel_order, "BK-1004", "again") == (409, "NOT_CANCELLABLE")
    assert code(client.cancel_order, "BK-1001", "shipped") == (409, "NOT_CANCELLABLE")


# --- shipping ------------------------------------------------------------------


def test_shipment_events_newest_first(client):
    s = client.get_shipment("BK-2002")
    assert s["carrier"] == "USPS" and s["delivered_at"] is None
    assert s["events"][0]["location"] == "Memphis, TN"
    times = [e["occurred_at"] for e in s["events"]]
    assert times == sorted(times, reverse=True) and all(t.endswith("Z") for t in times)
    assert client.get_shipment("BK-1004") is None


# --- returns -------------------------------------------------------------------


def test_create_return_and_its_refusals(client):
    r = client.create_return("BK-1002", ["HC-SAS-02", "HC-CDA-04"], "dupes")
    assert r["return_id"] == "RMA-1002-1" and r["refund_cents"] == 6000
    assert client.list_returns("BK-1002")[0]["items"] == [{"sku": "HC-CDA-04", "qty": 1}, {"sku": "HC-SAS-02", "qty": 1}]
    assert code(client.create_return, "BK-1002", ["HC-SAS-02"], "x") == (409, "ITEM_ALREADY_RETURNED")
    assert client.create_return("BK-1002", ["PB-FGQ-03"], "x")["return_id"] == "RMA-1002-2"
    assert code(client.create_return, "BK-1001", ["HC-LKA-01"], "x") == (409, "ORDER_NOT_DELIVERED")
    assert code(client.create_return, "BK-1003", ["NOPE"], "x") == (422, "SKU_NOT_IN_ORDER")
    assert code(client.create_return, "BK-9999", ["X"], "x") == (404, "ORDER_NOT_FOUND")


# --- support -------------------------------------------------------------------


def test_tickets_new_and_deduplicated(client):
    assert [t["ticket_id"] for t in client.list_tickets("CUS-002")] == ["ESC-1042"]
    again = client.create_ticket(customer_id="CUS-002", order_id="BK-2002", priority="high",
                                 subject="late", summary="Still not here")
    assert again == {"ticket_id": "ESC-1042", "status": "open", "existing": True}
    t = client.list_tickets("CUS-002")[0]
    assert t["priority"] == "high" and "Still not here" in t["summary"]
    new = client.create_ticket(customer_id=None, order_id=None, priority="normal", subject="x", summary="y")
    assert new == {"ticket_id": "ESC-1043", "status": "open", "existing": False}


def test_log_conversation(client):
    r = client.log_conversation(customer_id="CUS-001", outcome="contained",
                                transcript=[{"role": "user", "text": "hi"}], trace=[])
    assert r["conversation_id"] == "CNV-1"


def test_promotion_refund_once_and_bounded(client):
    r = client.apply_promotion("BK-1004", "WINTER15", 675)
    assert r["refund"] == {"refund_id": "REF-1004-1", "amount_cents": 675, "status": "pending"}
    assert code(client.apply_promotion, "BK-1004", "WINTER15", 675) == (409, "PROMO_ALREADY_APPLIED")
    assert code(client.apply_promotion, "BK-1001", "WINTER15", 999999) == (422, "INVALID_AMOUNT")
