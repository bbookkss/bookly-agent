"""Business rules, tested directly against the mock data and synthetic orders."""

from datetime import date, timedelta

from bookly import policy
from tests.conftest import TODAY


def codes(results):
    return {r.sku: r.reason_code for r in results}


def make_order(**overrides):
    order = {
        "order_id": "BK-9999",
        "email": "x@example.com",
        "status": "delivered",
        "delivered_at": "2026-11-01",
        "estimated_delivery": "2026-11-01",
        "items": [{"sku": "A", "title": "A", "format": "hardcover", "qty": 2, "unit_price_cents": 1000}],
        "shipping_cents": 499,
    }
    order.update(overrides)
    return order


# --- business days ---------------------------------------------------------


def test_business_days_skips_weekends():
    # Fri 2026-11-27 -> Mon 2026-11-30 is one business day.
    assert policy.business_days_between(date(2026, 11, 27), date(2026, 11, 30)) == 1


def test_business_days_zero_when_not_after():
    d = date(2026, 12, 2)
    assert policy.business_days_between(d, d) == 0
    assert policy.business_days_between(d, d - timedelta(days=3)) == 0


# --- return eligibility ----------------------------------------------------


def test_delivered_recently_all_items_eligible(store):
    results = policy.check_return_eligibility(store.order("BK-1002"), [], TODAY)
    assert all(r.eligible for r in results)
    assert sum(r.refund_cents for r in results) == 2800 + 1800 + 3200


def test_past_window_not_eligible(store):
    [r] = policy.check_return_eligibility(store.order("BK-1003"), [], TODAY)
    assert r.reason_code == policy.WINDOW_EXPIRED
    assert r.refund_cents == 0


def test_window_boundary_day_30_ok_day_31_not():
    order = make_order(delivered_at="2026-11-01")
    day30 = date(2026, 12, 1)
    assert policy.check_item_return(order, "A", day30).eligible
    assert policy.check_item_return(order, "A", day30 + timedelta(days=1)).reason_code == policy.WINDOW_EXPIRED


def test_ebook_not_returnable_hardcover_is(store):
    results = policy.check_return_eligibility(store.order("BK-2001"), [], TODAY)
    assert codes(results) == {"EB-NLW-08": policy.NON_RETURNABLE_FORMAT, "HC-ORL-09": policy.ELIGIBLE}


def test_in_transit_not_returnable(store):
    [r] = policy.check_return_eligibility(store.order("BK-1001"), [], TODAY)
    assert r.reason_code == policy.NOT_DELIVERED


def test_processing_not_returnable(store):
    results = policy.check_return_eligibility(store.order("BK-1004"), [], TODAY)
    assert {r.reason_code for r in results} == {policy.NOT_DELIVERED}


def test_unknown_sku(store):
    [r] = policy.check_return_eligibility(store.order("BK-1002"), ["NOPE"], TODAY)
    assert r.reason_code == policy.NOT_IN_ORDER


def test_already_returned():
    order = make_order()
    order["items"][0]["return_id"] = "RMA-9999-1"
    assert policy.check_item_return(order, "A", date(2026, 11, 5)).reason_code == policy.ALREADY_RETURNED


def test_cancelled_order_not_returnable():
    order = make_order(status="cancelled")
    assert policy.check_item_return(order, "A", date(2026, 11, 5)).reason_code == policy.ORDER_CANCELLED


def test_refund_uses_quantity_and_excludes_shipping():
    r = policy.check_item_return(make_order(), "A", date(2026, 11, 5))
    assert r.refund_cents == 2000


def test_duplicate_skus_checked_once(store):
    results = policy.check_return_eligibility(store.order("BK-1002"), ["HC-SAS-02", "HC-SAS-02"], TODAY)
    assert len(results) == 1


# --- cancellation ----------------------------------------------------------


def test_processing_order_cancellable_with_full_refund(store):
    check = policy.check_cancellation(store.order("BK-1004"))
    assert check.cancellable
    assert check.refund_cents == 3000 + 1500 + 0


def test_shipped_and_delivered_not_cancellable(store):
    assert not policy.check_cancellation(store.order("BK-1001")).cancellable
    assert not policy.check_cancellation(store.order("BK-1002")).cancellable


# --- late shipments --------------------------------------------------------


def test_late_shipment_detected(store):
    order = store.order("BK-2002")  # estimated 2026-11-17
    assert policy.business_days_late(order, TODAY) == 11
    assert policy.is_significantly_late(order, TODAY)


def test_on_time_in_transit_not_late(store):
    assert policy.business_days_late(store.order("BK-1001"), TODAY) == 0


def test_delivered_never_late(store):
    assert policy.business_days_late(store.order("BK-1002"), TODAY) == 0


def test_late_threshold_boundary():
    order = make_order(status="shipped", delivered_at=None, estimated_delivery="2026-11-23")  # Monday
    # Mon + 4 business days = Fri 11-27: 4 late, not significant. Mon 11-30: 5 late.
    assert not policy.is_significantly_late(order, date(2026, 11, 27))
    assert policy.is_significantly_late(order, date(2026, 11, 30))


def test_money_format():
    assert policy.money(7800) == "$78.00"
    assert policy.money(123456) == "$1,234.56"
