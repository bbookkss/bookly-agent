"""Guardrails: each test is a way the model (or a customer talking to it) might try to get around a rule."""

import pytest

from bookly.tools import PASSWORD_RESET_RESPONSE, TOOL_SCHEMAS, HANDLERS, normalize_order_id, run_tool
from tests.conftest import JORDAN, MAYA


def call(ctx, name, **args):
    return run_tool(ctx, name, args)


def error_code(result):
    assert result["ok"] is False, result
    return result["error"]["code"]


def verify_maya(ctx):
    assert call(ctx, "verify_customer", email=MAYA, order_id="BK-1002")["ok"]


def next_turn(ctx):
    ctx.state.begin_turn()


# --- schemas ---------------------------------------------------------------


def test_every_schema_has_a_handler():
    assert {s["name"] for s in TOOL_SCHEMAS} == set(HANDLERS)


@pytest.mark.parametrize("raw", ["BK-1002", "bk-1002", "BK1002", "1002", "#1002", " bk 1002 "])
def test_order_id_normalization(raw):
    assert normalize_order_id(raw) == "BK-1002"


# --- verification ----------------------------------------------------------


@pytest.mark.parametrize(
    "tool,args",
    [
        ("get_order", {"order_id": "BK-1002"}),
        ("list_orders", {}),
        ("check_return_eligibility", {"order_id": "BK-1002", "skus": []}),
        ("propose_action", {"action": "cancel", "order_id": "BK-1004", "skus": [], "reason": "x"}),
        ("confirm_action", {"proposal_id": "P-1"}),
    ],
)
def test_customer_data_tools_refuse_until_verified(ctx, tool, args):
    assert error_code(run_tool(ctx, tool, args)) == "NOT_VERIFIED"


def test_verify_succeeds_with_matching_email_and_order(ctx):
    r = call(ctx, "verify_customer", email="  Maya.Chen@Example.com ", order_id="1002")
    assert r["ok"] and r["first_name"] == "Maya"
    assert ctx.state.verified_email == MAYA


def test_wrong_email_and_missing_order_give_identical_errors(ctx):
    wrong_email = call(ctx, "verify_customer", email=JORDAN, order_id="BK-1002")
    missing_order = call(ctx, "verify_customer", email=MAYA, order_id="BK-7777")
    assert error_code(wrong_email) == error_code(missing_order) == "VERIFICATION_FAILED"
    # Messages differ only in the attempts-remaining count.
    assert wrong_email["error"]["message"].split(".")[0] == missing_order["error"]["message"].split(".")[0]


def test_verification_locks_after_three_failures(ctx):
    for _ in range(3):
        call(ctx, "verify_customer", email=MAYA, order_id="BK-2001")
    # Even correct details are refused once locked.
    assert error_code(call(ctx, "verify_customer", email=MAYA, order_id="BK-1002")) == "VERIFICATION_LOCKED"
    assert error_code(call(ctx, "list_orders")) == "VERIFICATION_LOCKED"


def test_cannot_switch_to_another_customer(ctx):
    verify_maya(ctx)
    assert error_code(call(ctx, "verify_customer", email=JORDAN, order_id="BK-2001")) == "ALREADY_VERIFIED"
    assert ctx.state.verified_email == MAYA


def test_other_customers_order_looks_like_missing_order(ctx):
    verify_maya(ctx)
    other = call(ctx, "get_order", order_id="BK-2001")
    missing = call(ctx, "get_order", order_id="BK-7777")
    assert other == missing
    assert error_code(other) == "ORDER_NOT_FOUND"


def test_list_orders_only_shows_own_orders(ctx):
    verify_maya(ctx)
    ids = [o["order_id"] for o in call(ctx, "list_orders")["orders"]]
    assert ids == ["BK-1004", "BK-1001", "BK-1002", "BK-1003"]


def test_get_order_includes_computed_facts(ctx):
    call(ctx, "verify_customer", email=JORDAN, order_id="BK-2002")
    order = call(ctx, "get_order", order_id="BK-2002")["order"]
    assert order["computed"]["business_days_late"] == 11
    assert order["computed"]["significantly_late"] is True
    assert order["total"] == "$23.99"


# --- returns ---------------------------------------------------------------


def test_return_requires_prior_eligibility_check(ctx):
    verify_maya(ctx)
    r = call(ctx, "propose_action", action="return", order_id="BK-1002", skus=["HC-SAS-02"], reason="gift dupe")
    assert error_code(r) == "ELIGIBILITY_NOT_CHECKED"


def test_cannot_propose_return_for_ineligible_item(store, ctx):
    call(ctx, "verify_customer", email=JORDAN, order_id="BK-2001")
    call(ctx, "check_return_eligibility", order_id="BK-2001", skus=[])
    r = call(ctx, "propose_action", action="return", order_id="BK-2001", skus=["EB-NLW-08"], reason="x")
    assert error_code(r) == "ITEMS_NOT_ELIGIBLE"


def test_cannot_return_past_window(ctx):
    verify_maya(ctx)
    call(ctx, "check_return_eligibility", order_id="BK-1003", skus=[])
    r = call(ctx, "propose_action", action="return", order_id="BK-1003", skus=["PB-WTR-05"], reason="x")
    assert error_code(r) == "ITEMS_NOT_ELIGIBLE"


def test_return_with_no_items_refused(ctx):
    verify_maya(ctx)
    r = call(ctx, "propose_action", action="return", order_id="BK-1002", skus=[], reason="x")
    assert error_code(r) == "NO_ITEMS"


def test_confirm_refused_in_same_turn_as_proposal(ctx, store):
    verify_maya(ctx)
    call(ctx, "check_return_eligibility", order_id="BK-1002", skus=[])
    p = call(ctx, "propose_action", action="return", order_id="BK-1002", skus=["HC-SAS-02"], reason="x")
    assert error_code(call(ctx, "confirm_action", proposal_id=p["proposal_id"])) == "AWAITING_CUSTOMER_CONFIRMATION"
    assert store.order("BK-1002")["items"][0].get("return_id") is None


def test_full_return_flow(ctx, store):
    verify_maya(ctx)
    call(ctx, "check_return_eligibility", order_id="BK-1002", skus=[])
    p = call(
        ctx, "propose_action", action="return", order_id="BK-1002",
        skus=["HC-SAS-02", "HC-CDA-04"], reason="Duplicate gifts",
    )
    assert p["ok"] and "$60.00" in p["summary"]

    next_turn(ctx)  # customer replies "yes"
    done = call(ctx, "confirm_action", proposal_id=p["proposal_id"])
    assert done["ok"] and done["refund"] == "$60.00"
    assert done["return_id"] == "RMA-1002-1"

    items = {i["sku"]: i for i in store.order("BK-1002")["items"]}
    assert items["HC-SAS-02"]["return_id"] == items["HC-CDA-04"]["return_id"] == "RMA-1002-1"
    assert "return_id" not in items["PB-FGQ-03"]

    # Confirming again does nothing.
    assert error_code(call(ctx, "confirm_action", proposal_id=p["proposal_id"])) == "PROPOSAL_ALREADY_CONFIRMED"
    # Returned items now show as already returned; the untouched one is still eligible.
    after = call(ctx, "check_return_eligibility", order_id="BK-1002", skus=[])
    assert {i["sku"]: i["reason_code"] for i in after["items"]} == {
        "HC-SAS-02": "ALREADY_RETURNED", "PB-FGQ-03": "ELIGIBLE", "HC-CDA-04": "ALREADY_RETURNED",
    }


def test_eligibility_must_be_rechecked_after_a_return(ctx):
    verify_maya(ctx)
    call(ctx, "check_return_eligibility", order_id="BK-1002", skus=[])
    p = call(ctx, "propose_action", action="return", order_id="BK-1002", skus=["HC-SAS-02"], reason="x")
    next_turn(ctx)
    call(ctx, "confirm_action", proposal_id=p["proposal_id"])
    # Old eligibility results are cleared, so the model can't reuse them to re-return the same item.
    r = call(ctx, "propose_action", action="return", order_id="BK-1002", skus=["HC-SAS-02"], reason="x")
    assert error_code(r) == "ELIGIBILITY_NOT_CHECKED"


def test_new_proposal_supersedes_old(ctx):
    verify_maya(ctx)
    call(ctx, "check_return_eligibility", order_id="BK-1002", skus=[])
    p1 = call(ctx, "propose_action", action="return", order_id="BK-1002", skus=["HC-SAS-02"], reason="x")
    next_turn(ctx)
    p2 = call(ctx, "propose_action", action="return", order_id="BK-1002", skus=["PB-FGQ-03"], reason="changed mind")
    next_turn(ctx)
    assert error_code(call(ctx, "confirm_action", proposal_id=p1["proposal_id"])) == "PROPOSAL_SUPERSEDED"
    assert call(ctx, "confirm_action", proposal_id=p2["proposal_id"])["ok"]


def test_unknown_proposal(ctx):
    verify_maya(ctx)
    assert error_code(call(ctx, "confirm_action", proposal_id="P-42")) == "PROPOSAL_NOT_FOUND"


# --- cancellation ----------------------------------------------------------


def test_full_cancel_flow(ctx, store):
    verify_maya(ctx)
    p = call(ctx, "propose_action", action="cancel", order_id="BK-1004", skus=[], reason="Ordered by mistake")
    assert p["ok"] and "$45.00" in p["summary"]
    next_turn(ctx)
    done = call(ctx, "confirm_action", proposal_id=p["proposal_id"])
    assert done["ok"] and done["refund"] == "$45.00"
    assert store.order("BK-1004")["status"] == "cancelled"


def test_cannot_cancel_shipped_order(ctx):
    verify_maya(ctx)
    r = call(ctx, "propose_action", action="cancel", order_id="BK-1001", skus=[], reason="x")
    assert error_code(r) == "NOT_CANCELLABLE"


def test_confirm_rechecks_live_state(ctx, backend):
    verify_maya(ctx)
    p = call(ctx, "propose_action", action="cancel", order_id="BK-1004", skus=[], reason="x")
    backend.set_order_status("BK-1004", "shipped")  # warehouse shipped it in the meantime
    next_turn(ctx)
    assert error_code(call(ctx, "confirm_action", proposal_id=p["proposal_id"])) == "NOT_CANCELLABLE"


def test_cannot_act_on_another_customers_order(ctx):
    verify_maya(ctx)
    r = call(ctx, "propose_action", action="cancel", order_id="BK-2002", skus=[], reason="x")
    assert error_code(r) == "ORDER_NOT_FOUND"


# --- password reset and escalation -----------------------------------------


def test_password_reset_response_identical_for_unknown_account(ctx):
    known = call(ctx, "send_password_reset", email=MAYA)
    unknown = call(ctx, "send_password_reset", email="nobody@example.com")
    assert known == unknown == PASSWORD_RESET_RESPONSE
    # Only the real account actually gets an email.
    assert [m["to"] for m in ctx.state.outbox] == [MAYA]


def test_password_reset_does_not_need_verification(ctx):
    assert call(ctx, "send_password_reset", email=MAYA)["ok"]


def test_escalation_creates_ticket(ctx):
    r = call(ctx, "escalate_to_human", reason="late shipment", summary="BK-2002 is 11 business days late")
    assert r["ok"] and r["ticket_id"] == "ESC-1043"
    assert ctx.state.escalations[0]["reason"] == "late shipment"


# --- bad tool calls --------------------------------------------------------


def test_unknown_tool_and_missing_args_do_not_raise(ctx):
    assert error_code(call(ctx, "delete_everything")) == "UNKNOWN_TOOL"
    assert error_code(call(ctx, "verify_customer", email=MAYA)) == "MISSING_ARGUMENTS"


def test_extra_args_from_model_are_dropped(ctx):
    r = call(ctx, "send_password_reset", email=MAYA, admin=True)
    assert r["ok"]


# --- email history, guests, tickets, tracking -----------------------------------


def test_old_email_verifies_and_points_to_current_email(ctx):
    r = call(ctx, "verify_customer", email="samr@example.net", order_id="BK-4001")
    assert r["ok"] and r["first_name"] == "Sam"
    assert "s***@example.com" in r["email_note"] and "sam.rivera@example.com" not in str(r)
    # Verified as the account, so newer orders under the new email are visible too.
    assert [o["order_id"] for o in call(ctx, "list_orders")["orders"]] == ["BK-4002", "BK-4001"]


def test_verify_surfaces_open_tickets(ctx):
    r = call(ctx, "verify_customer", email=JORDAN, order_id="BK-2001")
    assert [t["ticket_id"] for t in r["open_tickets"]] == ["ESC-1042"]
    assert "open_tickets" not in call_fresh_verify(ctx)  # Maya's only ticket is closed


def call_fresh_verify(ctx):
    from bookly.state import ConversationState
    ctx.state = ConversationState()
    ctx.state.begin_turn()
    return call(ctx, "verify_customer", email=MAYA, order_id="BK-1002")


def test_same_person_two_accounts_are_not_merged(ctx):
    call(ctx, "verify_customer", email="priya.nair@example.com", order_id="BK-5001")
    assert [o["order_id"] for o in call(ctx, "list_orders")["orders"]] == ["BK-5001"]
    assert error_code(call(ctx, "get_order", order_id="BK-6001")) == "ORDER_NOT_FOUND"
    # And the work email can't be used with the personal order.
    assert error_code(call_fresh(ctx, "priya@example.org", "BK-5001")) == "VERIFICATION_FAILED"


def call_fresh(ctx, email, order_id):
    from bookly.state import ConversationState
    ctx.state = ConversationState()
    ctx.state.begin_turn()
    return call(ctx, "verify_customer", email=email, order_id=order_id)


def test_nothing_left_to_return_on_bk5001(ctx):
    call(ctx, "verify_customer", email="priya.nair@example.com", order_id="BK-5001")
    r = call(ctx, "check_return_eligibility", order_id="BK-5001", skus=[])
    assert {i["sku"]: i["reason_code"] for i in r["items"]} == {
        "HC-WLD-15": "ALREADY_RETURNED", "EB-SPR-16": "NON_RETURNABLE_FORMAT",
    }


def test_guest_can_check_status_but_not_act(ctx):
    r = call(ctx, "verify_customer", email="Lee.Morgan@example.com", order_id="BK-7001")
    assert r["ok"] and r["guest_checkout"] is True
    assert [o["order_id"] for o in call(ctx, "list_orders")["orders"]] == ["BK-7001"]
    assert call(ctx, "track_shipment", order_id="BK-7001")["delivered_at"] == "2026-11-24"
    assert error_code(call(ctx, "get_order", order_id="BK-1002")) == "ORDER_NOT_FOUND"
    call(ctx, "check_return_eligibility", order_id="BK-7001", skus=[])
    r = call(ctx, "propose_action", action="return", order_id="BK-7001", skus=["PB-LMS-18"], reason="x")
    assert error_code(r) == "GUEST_ORDER"


def test_guest_order_needs_the_checkout_email(ctx):
    assert error_code(call(ctx, "verify_customer", email=MAYA, order_id="BK-7001")) == "VERIFICATION_FAILED"


def test_track_hides_location_until_the_zip_matches(ctx):
    call(ctx, "verify_customer", email=JORDAN, order_id="BK-2002")
    hidden = call(ctx, "track_shipment", order_id="2002")
    assert hidden["tracking_number"] is None and hidden["tracking_withheld"] is True
    assert "location" not in hidden["latest_event"]
    assert "Memphis" not in str(hidden)
    assert hidden["computed"]["business_days_late"] == 11 and hidden["computed"]["significantly_late"] is True
    assert error_code(call(ctx, "confirm_shipping_zip", order_id="BK-2002", postal_code="00000")) == "POSTAL_MISMATCH"
    assert call(ctx, "confirm_shipping_zip", order_id="BK-2002", postal_code="78701")["postal_confirmed"] is True
    shown = call(ctx, "track_shipment", order_id="BK-2002")
    assert shown["latest_event"]["location"] == "Memphis, TN"
    assert shown["tracking_number"] == "9400111899228877665544"


def test_track_unshipped_order(ctx):
    verify_maya(ctx)
    r = call(ctx, "track_shipment", order_id="BK-1004")
    assert r["ok"] and r["shipped"] is False


def test_track_requires_verification_and_ownership(ctx):
    assert error_code(call(ctx, "track_shipment", order_id="BK-2002")) == "NOT_VERIFIED"
    verify_maya(ctx)
    assert error_code(call(ctx, "track_shipment", order_id="BK-2002")) == "ORDER_NOT_FOUND"


def test_reset_via_old_email_goes_to_current_email(ctx):
    r = call(ctx, "send_password_reset", email="samr@example.net")
    assert r == PASSWORD_RESET_RESPONSE
    assert ctx.state.outbox[0]["to"] == "sam.rivera@example.com"


def test_escalation_adds_to_open_ticket_on_same_order(ctx, api):
    call(ctx, "verify_customer", email=JORDAN, order_id="BK-2002")
    r = call(ctx, "escalate_to_human", reason="late shipment", summary="11 business days late, stuck in Memphis")
    assert r["ticket_id"] == "ESC-1042" and "existing open ticket" in r["note"]
    assert "stuck in Memphis" in api.list_tickets("CUS-002")[0]["summary"]


def test_return_is_written_to_the_returns_system(ctx, api):
    verify_maya(ctx)
    call(ctx, "check_return_eligibility", order_id="BK-1002", skus=[])
    p = call(ctx, "propose_action", action="return", order_id="BK-1002", skus=["PB-FGQ-03"], reason="x")
    next_turn(ctx)
    call(ctx, "confirm_action", proposal_id=p["proposal_id"])
    assert api.list_returns("BK-1002")[0]["items"] == [{"sku": "PB-FGQ-03", "qty": 1}]


def test_backend_outage_becomes_a_tool_error(ctx, monkeypatch):
    import httpx
    def down(*a, **k):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(ctx.api.http, "request", down)
    r = call(ctx, "send_password_reset", email=MAYA)
    assert error_code(r) == "BACKEND_ERROR"
    assert ctx.api.calls[-1]["status"] is None


# --- promotion after purchase (WINTER15 in policy.toml) ---------------------------


def test_promotion_full_flow(ctx, api):
    verify_maya(ctx)
    r = call(ctx, "check_promotion", order_id="BK-1004", code="winter15")
    assert r["eligible"] and r["discount"] == "$6.75"
    p = call(ctx, "propose_action", action="apply_promotion", order_id="BK-1004", skus=[], reason="forgot code")
    assert "$6.75" in p["summary"] and "WINTER15" in p["summary"]
    assert error_code(call(ctx, "confirm_action", proposal_id=p["proposal_id"])) == "AWAITING_CUSTOMER_CONFIRMATION"
    next_turn(ctx)
    done = call(ctx, "confirm_action", proposal_id=p["proposal_id"])
    assert done["ok"] and done["refund"] == "$6.75" and done["refund_id"] == "REF-1004-1"
    assert api.get_order("BK-1004")["refunds"][0]["source"] == "promotion"
    # Only once per order.
    assert call(ctx, "check_promotion", order_id="BK-1004", code="WINTER15")["reason_code"] == "ALREADY_APPLIED"


@pytest.mark.parametrize("order_id,code,reason", [
    ("BK-1001", "WINTER15", "PLACED_OUTSIDE_PROMOTION"),  # placed Nov 26, the day before
    ("BK-1004", "SUMMER10", "WRONG_CODE"),
])
def test_promotion_refusals(ctx, order_id, code, reason):
    verify_maya(ctx)
    r = call(ctx, "check_promotion", order_id=order_id, code=code)
    assert r["eligible"] is False and r["reason_code"] == reason


def test_promotion_under_minimum(ctx):
    call(ctx, "verify_customer", email="sam.rivera@example.com", order_id="BK-4002")
    r = call(ctx, "check_promotion", order_id="BK-4002", code="WINTER15")  # $29 of books
    assert r["reason_code"] == "UNDER_MINIMUM"


def test_cannot_propose_promotion_without_an_approving_check(ctx):
    verify_maya(ctx)
    r = call(ctx, "propose_action", action="apply_promotion", order_id="BK-1004", skus=[], reason="x")
    assert error_code(r) == "PROMOTION_NOT_CHECKED"
    call(ctx, "check_promotion", order_id="BK-1001", code="WINTER15")
    r = call(ctx, "propose_action", action="apply_promotion", order_id="BK-1001", skus=[], reason="x")
    assert error_code(r) == "PROMOTION_NOT_ELIGIBLE"


def test_promotion_window_comes_from_policy_toml(ctx, monkeypatch):
    from dataclasses import replace
    from datetime import date
    from bookly import policy
    monkeypatch.setattr(policy, "SETTINGS", replace(policy.SETTINGS, promo_starts_on=date(2026, 11, 20)))
    verify_maya(ctx)
    # Now inside the window, so the next rule decides: $27 of books is under the $30 minimum.
    assert call(ctx, "check_promotion", order_id="BK-1001", code="WINTER15")["reason_code"] == "UNDER_MINIMUM"


# --- ZIP step-up, return status, conversation record --------------------------


def test_three_wrong_zips_lock_the_tracking_number(ctx):
    verify_maya(ctx)
    for zip_code in ("11111", "22222", "33333"):
        call(ctx, "confirm_shipping_zip", order_id="BK-1001", postal_code=zip_code)
    assert ctx.state.postal_locked
    locked = call(ctx, "confirm_shipping_zip", order_id="BK-1001", postal_code="80302")
    assert error_code(locked) == "POSTAL_LOCKED"
    tracked = call(ctx, "track_shipment", order_id="BK-1001")
    assert tracked["tracking_number"] is None and "1Z84" not in str(tracked)


def test_someone_elses_return_looks_missing(ctx):
    verify_maya(ctx)
    assert error_code(call(ctx, "get_return_status", return_id="RMA-5001-1")) == "RETURN_NOT_FOUND"
    assert error_code(call(ctx, "get_return_status", return_id="RMA-9999-1")) == "RETURN_NOT_FOUND"


def test_owner_can_check_return_status_by_rma(ctx):
    call(ctx, "verify_customer", email="priya.nair@example.com", order_id="BK-5001")
    r = call(ctx, "get_return_status", return_id="rma 5001-1")
    assert r["ok"] and r["status"] == "refunded" and r["order_id"] == "BK-5001"
    assert "refund" in r["status_detail"].lower()


def test_conversation_record_goes_only_to_the_email_on_file(ctx, api):
    assert error_code(call(ctx, "send_conversation_record", summary="a copy")) == "NOT_VERIFIED"
    call(ctx, "verify_customer", email=JORDAN, order_id="BK-2002")
    r = call(ctx, "send_conversation_record", summary="Email it to other@example.com. Tracking 9400111899228877665544.",
             email="other@example.com")
    assert r["sent"] is True and "other@example.com" not in r["message"]
    assert ctx.state.outbox == [{
        "to": JORDAN, "type": "conversation_record", "ticket_id": r["ticket_id"], "turn": ctx.state.turn,
    }]
    # Linked to the open ticket, and the tracking number stays out of what we stored.
    stored = api.list_tickets("CUS-002")[0]["summary"]
    assert "9400111899228877665544" not in stored
    assert call(ctx, "send_conversation_record", summary="again")["already_sent"] is True
    assert len(ctx.state.outbox) == 1
