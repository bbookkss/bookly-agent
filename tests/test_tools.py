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


def test_confirm_refused_in_same_turn_as_proposal(ctx):
    verify_maya(ctx)
    call(ctx, "check_return_eligibility", order_id="BK-1002", skus=[])
    p = call(ctx, "propose_action", action="return", order_id="BK-1002", skus=["HC-SAS-02"], reason="x")
    assert error_code(call(ctx, "confirm_action", proposal_id=p["proposal_id"])) == "AWAITING_CUSTOMER_CONFIRMATION"
    assert ctx.store.order("BK-1002")["items"][0].get("return_id") is None


def test_full_return_flow(ctx):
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

    items = {i["sku"]: i for i in ctx.store.order("BK-1002")["items"]}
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


def test_full_cancel_flow(ctx):
    verify_maya(ctx)
    p = call(ctx, "propose_action", action="cancel", order_id="BK-1004", skus=[], reason="Ordered by mistake")
    assert p["ok"] and "$45.00" in p["summary"]
    next_turn(ctx)
    done = call(ctx, "confirm_action", proposal_id=p["proposal_id"])
    assert done["ok"] and done["refund"] == "$45.00"
    assert ctx.store.order("BK-1004")["status"] == "cancelled"


def test_cannot_cancel_shipped_order(ctx):
    verify_maya(ctx)
    r = call(ctx, "propose_action", action="cancel", order_id="BK-1001", skus=[], reason="x")
    assert error_code(r) == "NOT_CANCELLABLE"


def test_confirm_rechecks_live_state(ctx):
    verify_maya(ctx)
    p = call(ctx, "propose_action", action="cancel", order_id="BK-1004", skus=[], reason="x")
    ctx.store.order("BK-1004")["status"] = "shipped"  # warehouse shipped it in the meantime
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
    assert r["ok"] and r["ticket_id"] == "ESC-1"
    assert ctx.state.escalations[0]["reason"] == "late shipment"


# --- dispatch robustness ---------------------------------------------------


def test_unknown_tool_and_missing_args_do_not_raise(ctx):
    assert error_code(call(ctx, "delete_everything")) == "UNKNOWN_TOOL"
    assert error_code(call(ctx, "verify_customer", email=MAYA)) == "MISSING_ARGUMENTS"


def test_extra_args_from_model_are_dropped(ctx):
    r = call(ctx, "send_password_reset", email=MAYA, admin=True)
    assert r["ok"]
