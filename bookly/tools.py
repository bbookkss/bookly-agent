"""Tools the agent can call, and the guardrails around them.

Every guardrail is enforced here in code. The prompt explains the rules so the model behaves well,
but if the model ignores the prompt, these checks still hold:

  1. Customer-data tools refuse until the customer is verified (email + order ID match).
  2. A verified customer can only see their own orders. Someone else's order looks exactly like a
     missing one, so the tool can't be used to probe which order IDs exist.
  3. Returns can only be proposed for items an eligibility check approved in this conversation.
  4. confirm_action refuses unless the proposal was made in an EARLIER turn, so the customer has
     seen the summary and replied before anything executes.
  5. send_password_reset returns the same response whether or not the account exists.

Tools never touch the database. They call the Bookly API (bookly/client.py), and they are
deliberately narrower than it: no tool takes a customer_id. The customer comes from verification,
which only code can set.

Results are plain dicts. Failures come back as {"ok": False, "error": {"code", "message"}} so the
model can recover (ask for the right info, escalate) instead of the loop crashing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Callable

from bookly import policy
from bookly.client import BooklyClient
from bookly.errors import ApiError
from bookly.state import MAX_VERIFY_ATTEMPTS, ConversationState, Proposal


@dataclass
class ToolContext:
    api: BooklyClient
    state: ConversationState
    today: date


# ---------------------------------------------------------------------------
# Schemas sent to the model
# ---------------------------------------------------------------------------

_ORDER_ID = {"type": "string", "description": "Bookly order ID, e.g. BK-1002."}
_SKUS = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Item SKUs from get_order. Use exactly the SKUs the customer chose.",
}

TOOL_SCHEMAS: list[dict] = [
    {
        "name": "verify_customer",
        "description": (
            "Verify the customer's identity using the email on the account and one of their order IDs. "
            "Required before any tool that reads or changes order data. Ask the customer for both values; "
            "never guess or reuse values the customer did not give you. The result may include open support "
            "tickets the customer already has, and a note if they used a previous email."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "email": {"type": "string", "description": "Email address the customer gave."},
                "order_id": _ORDER_ID,
            },
            "required": ["email", "order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_order",
        "description": (
            "Get full details for one of the verified customer's orders: status, items with SKUs, tracking, "
            "dates, and computed facts (days since delivery, return window end, business days late, "
            "whether it can be cancelled). Use these computed facts instead of doing date math yourself."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"order_id": _ORDER_ID},
            "required": ["order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_orders",
        "description": "List the verified customer's orders, newest first, with status, items, and totals.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "track_shipment",
        "description": (
            "Live carrier tracking for one of the verified customer's orders: carrier, tracking number, "
            "estimated and actual delivery, business days late, and the tracking history newest first."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"order_id": _ORDER_ID},
            "required": ["order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "check_return_eligibility",
        "description": (
            "Check which items in an order can be returned under Bookly policy, and the refund for each. "
            "Pass an empty skus list to check every item. Must be called before proposing a return."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"order_id": _ORDER_ID, "skus": _SKUS},
            "required": ["order_id", "skus"],
            "additionalProperties": False,
        },
    },
    {
        "name": "check_promotion",
        "description": (
            "Check whether a promotion code can be applied to one of the verified customer's orders after "
            "purchase, and how much it would refund. Bookly policy decides; do not work it out yourself. "
            "Must be called before proposing apply_promotion."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": _ORDER_ID,
                "code": {"type": "string", "description": "The promotion code the customer gave, e.g. WINTER15."},
            },
            "required": ["order_id", "code"],
            "additionalProperties": False,
        },
    },
    {
        "name": "propose_action",
        "description": (
            "Prepare a return, a cancellation, or a promotion refund. Does NOT execute anything. Returns a "
            "proposal_id and a summary you must show the customer word for word, then ask them to confirm. "
            "For action=cancel or apply_promotion, skus is ignored; pass an empty list."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["return", "cancel", "apply_promotion"]},
                "order_id": _ORDER_ID,
                "skus": _SKUS,
                "reason": {"type": "string", "description": "The customer's reason, in their words."},
            },
            "required": ["action", "order_id", "skus", "reason"],
            "additionalProperties": False,
        },
    },
    {
        "name": "confirm_action",
        "description": (
            "Execute a proposal after the customer has explicitly agreed to the summary in a later message. "
            "Never call this in the same reply as propose_action."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"proposal_id": {"type": "string"}},
            "required": ["proposal_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "send_password_reset",
        "description": (
            "Send a password reset link to an email address. Does not require verification. The response "
            "is identical whether or not an account exists, so never tell the customer whether it does."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"email": {"type": "string"}},
            "required": ["email"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_human",
        "description": (
            "Hand the conversation to a human support agent. Use when policy says to, when the customer "
            "asks for a person, or when you cannot resolve the issue with the tools you have."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Short reason code or phrase, e.g. 'late shipment'."},
                "summary": {
                    "type": "string",
                    "description": "What the customer needs and what has been done so far, for the human agent.",
                },
            },
            "required": ["reason", "summary"],
            "additionalProperties": False,
        },
    },
]

# Tools that touch customer data and therefore require verification.
REQUIRES_VERIFICATION = frozenset(
    {"get_order", "list_orders", "track_shipment", "check_return_eligibility", "check_promotion",
     "propose_action", "confirm_action"}
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _err(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def normalize_email(value: str) -> str:
    return (value or "").strip().lower()


def normalize_order_id(value: str) -> str:
    """Accept 'bk-1002', 'BK1002', '1002', '#1002' and normalize to 'BK-1002'."""
    v = (value or "").strip().upper().lstrip("#")
    m = re.fullmatch(r"(?:BK)?-?\s*(\d+)", v)
    return f"BK-{m.group(1)}" if m else v


def _load_order(ctx: ToolContext, order_id: str, order: dict | None = None) -> dict | None:
    """One order as the tools see it, assembled from three systems: orders, shipping, returns."""
    order = order or ctx.api.get_order(order_id)
    if order is None:
        return None
    shipment = ctx.api.get_shipment(order_id) or {}
    returned = {i["sku"]: r["return_id"] for r in ctx.api.list_returns(order_id) for i in r["items"]}
    items = []
    for item in order["items"]:
        row = dict(item)
        if item["sku"] in returned:
            row["return_id"] = returned[item["sku"]]
        items.append(row)
    return {
        "order_id": order["order_id"],
        "customer_id": order["customer_id"],
        "email_at_purchase": order["email_at_purchase"],
        "status": order["status"],
        "placed_at": order["placed_at"],
        "shipped_at": shipment.get("shipped_at"),
        "estimated_delivery": shipment.get("estimated_delivery"),
        "delivered_at": shipment.get("delivered_at"),
        "carrier": shipment.get("carrier"),
        "tracking_number": shipment.get("tracking_number"),
        "items": items,
        "shipping_cents": order["shipping_cents"],
        "refunds": order.get("refunds", []),
    }


def _owns(state: ConversationState, order: dict) -> bool:
    if state.verified_customer_id:
        return order["customer_id"] == state.verified_customer_id
    return state.verified_guest_order == order["order_id"]


def _owned_order(ctx: ToolContext, order_id: str) -> dict | None:
    order_id = normalize_order_id(order_id)
    # Check ownership on the cheap order record before fetching shipping and returns.
    head = ctx.api.get_order(order_id)
    if head is None or not _owns(ctx.state, head):
        return None
    return _load_order(ctx, order_id, head)


def _mask_email(email: str) -> str:
    name, _, domain = email.partition("@")
    return f"{name[0]}***@{domain}" if name else email


_ORDER_NOT_FOUND = _err(
    "ORDER_NOT_FOUND",
    "No order with that ID on this customer's account. Ask the customer to double-check the order number.",
)


def _item_view(item: dict) -> dict:
    view = {
        "sku": item["sku"],
        "title": item["title"],
        "format": item["format"],
        "qty": item["qty"],
        "price": policy.money(item["unit_price_cents"]),
    }
    if item.get("return_id"):
        view["return_id"] = item["return_id"]
    return view


def _order_view(order: dict, today: date) -> dict:
    delivered = policy.parse_date(order.get("delivered_at"))
    deadline = policy.return_deadline(order)
    cancel = policy.check_cancellation(order)
    view = {
        "order_id": order["order_id"],
        "status": order["status"],
        "placed_at": order["placed_at"],
        "shipped_at": order["shipped_at"],
        "estimated_delivery": order["estimated_delivery"],
        "delivered_at": order["delivered_at"],
        "carrier": order["carrier"],
        "tracking_number": order["tracking_number"],
        "items": [_item_view(i) for i in order["items"]],
        "shipping": policy.money(order["shipping_cents"]),
        "total": policy.money(policy.order_total_cents(order)),
        "computed": {
            "today": today.isoformat(),
            "days_since_delivery": (today - delivered).days if delivered else None,
            "return_window_ends": deadline.isoformat() if deadline else None,
            "return_window_open": bool(deadline and today <= deadline),
            "business_days_late": policy.business_days_late(order, today),
            "significantly_late": policy.is_significantly_late(order, today),
            "cancellable": cancel.cancellable,
        },
    }
    return view


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


def verify_customer(ctx: ToolContext, email: str, order_id: str) -> dict:
    state = ctx.state
    email = normalize_email(email)
    order_id = normalize_order_id(order_id)

    if state.is_verified:
        if email == state.verified_email:
            return {"ok": True, "already_verified": True, "email": state.verified_email}
        return _err(
            "ALREADY_VERIFIED",
            "This conversation is already verified for a different customer. One customer per conversation; "
            "the other person should start a new chat.",
        )
    if state.verification_locked:
        return _err(
            "VERIFICATION_LOCKED",
            "Too many failed verification attempts. Do not try again; offer to escalate to a human agent.",
        )

    order = ctx.api.get_order(order_id)
    customer = ctx.api.lookup_customer(email)
    is_owner = bool(order and customer and order["customer_id"] == customer["customer_id"])
    # Guest checkout: no account, so the order's own checkout email is the proof.
    is_guest = bool(order and not customer and order["customer_id"] is None and order["email_at_purchase"] == email)
    if not (is_owner or is_guest):
        state.failed_verifications += 1
        remaining = MAX_VERIFY_ATTEMPTS - state.failed_verifications
        # Same message whether the order is missing or the email is wrong: no hint about which.
        return _err(
            "VERIFICATION_FAILED",
            "That email and order number don't match our records. "
            f"{remaining} attempt(s) left. Ask the customer to check both values.",
        )

    state.verified_email = email
    state.selected_order_id = order_id
    if is_guest:
        state.verified_guest_order = order_id
        return {
            "ok": True,
            "verified": True,
            "guest_checkout": True,
            "order_id": order_id,
            "note": (
                "Guest checkout order with no Bookly account. You can share status and tracking for this "
                "order only. Returns, cancellations and account changes for guest orders go to the support "
                "team: offer to escalate."
            ),
        }

    state.verified_customer_id = customer["customer_id"]
    result = {
        "ok": True,
        "verified": True,
        "first_name": customer["name"].split(" ")[0],
        "order_id": order_id,
    }
    if customer["matched_on"] == "previous_email":
        result["email_note"] = (
            "The customer used a previous email. The account's current email is "
            f"{_mask_email(customer['email'])}; mention that confirmations and labels go there."
        )
    open_tickets = [t for t in ctx.api.list_tickets(customer["customer_id"]) if t["status"] == "open"]
    if open_tickets:
        result["open_tickets"] = open_tickets
    return result


def get_order(ctx: ToolContext, order_id: str) -> dict:
    order = _owned_order(ctx, order_id)
    if order is None:
        return _ORDER_NOT_FOUND
    ctx.state.selected_order_id = order["order_id"]
    return {"ok": True, "order": _order_view(order, ctx.today)}


def list_orders(ctx: ToolContext) -> dict:
    state = ctx.state
    if state.verified_customer_id:
        orders = ctx.api.list_orders(state.verified_customer_id)
    else:  # guest: only the one order they proved
        order = ctx.api.get_order(state.verified_guest_order)
        orders = [order] if order else []
    rows = [
        {
            "order_id": o["order_id"],
            "placed_at": o["placed_at"],
            "status": o["status"],
            "items": [f'{i["title"]} ({i["format"]})' for i in o["items"]],
            "total": policy.money(policy.order_total_cents(o)),
        }
        for o in orders
    ]
    return {"ok": True, "orders": rows}


def track_shipment(ctx: ToolContext, order_id: str) -> dict:
    order = ctx.api.get_order(normalize_order_id(order_id))
    if order is None or not _owns(ctx.state, order):
        return _ORDER_NOT_FOUND
    ctx.state.selected_order_id = order["order_id"]
    shipment = ctx.api.get_shipment(order["order_id"])
    if shipment is None:
        return {
            "ok": True,
            "order_id": order["order_id"],
            "shipped": False,
            "status": order["status"],
            "message": "This order has not shipped yet, so there is no tracking.",
        }
    dated = {**order, "estimated_delivery": shipment["estimated_delivery"], "delivered_at": shipment["delivered_at"]}
    return {
        "ok": True,
        "order_id": order["order_id"],
        "shipped": True,
        "carrier": shipment["carrier"],
        "tracking_number": shipment["tracking_number"],
        "status": shipment["status"],
        "estimated_delivery": shipment["estimated_delivery"],
        "delivered_at": shipment["delivered_at"],
        "latest_event": shipment["events"][0] if shipment["events"] else None,
        "events": shipment["events"][:10],
        "computed": {
            "today": ctx.today.isoformat(),
            "business_days_late": policy.business_days_late(dated, ctx.today),
            "significantly_late": policy.is_significantly_late(dated, ctx.today),
        },
    }


def check_return_eligibility(ctx: ToolContext, order_id: str, skus: list[str]) -> dict:
    order = _owned_order(ctx, order_id)
    if order is None:
        return _ORDER_NOT_FOUND
    results = policy.check_return_eligibility(order, skus, ctx.today)
    recorded = ctx.state.eligibility.setdefault(order["order_id"], {})
    for r in results:
        recorded[r.sku] = r.to_dict()
    ctx.state.selected_order_id = order["order_id"]
    deadline = policy.return_deadline(order)
    return {
        "ok": True,
        "order_id": order["order_id"],
        "return_window_ends": deadline.isoformat() if deadline else None,
        "items": [r.to_dict() for r in results],
        "eligible_refund_total": policy.money(sum(r.refund_cents for r in results)),
    }


def check_promotion(ctx: ToolContext, order_id: str, code: str) -> dict:
    order = _owned_order(ctx, order_id)
    if order is None:
        return _ORDER_NOT_FOUND
    result = policy.check_promotion(order, code, ctx.today)
    ctx.state.selected_order_id = order["order_id"]
    ctx.state.promo_checks[order["order_id"]] = {
        **result.to_dict(), "code": (code or "").strip().upper(), "discount_cents": result.discount_cents,
    }
    return {"ok": True, "order_id": order["order_id"], "code": (code or "").strip().upper(), **result.to_dict()}


def _supersede_pending(state: ConversationState, order_id: str) -> None:
    for p in state.proposals.values():
        if p.order_id == order_id and p.status == "pending":
            p.status = "superseded"


def propose_action(ctx: ToolContext, action: str, order_id: str, skus: list[str], reason: str) -> dict:
    order = _owned_order(ctx, order_id)
    if order is None:
        return _ORDER_NOT_FOUND
    oid = order["order_id"]
    state = ctx.state
    if order["customer_id"] is None:
        return _err(
            "GUEST_ORDER",
            "Returns and cancellations for guest checkout orders are handled by the support team. Offer to escalate.",
        )

    if action == "cancel":
        check = policy.check_cancellation(order)
        if not check.cancellable:
            return _err("NOT_CANCELLABLE", check.reason)
        skus = [i["sku"] for i in order["items"]]
        refund = check.refund_cents
        summary = (
            f"Cancel order {oid} ({len(skus)} item{'s' if len(skus) != 1 else ''}: "
            f"{', '.join(i['title'] for i in order['items'])}). "
            f"Full refund of {policy.money(refund)}, including shipping, to your original payment method "
            f"within {policy.SETTINGS.cancel_refund_timeline}."
        )
    elif action == "return":
        skus = list(dict.fromkeys(skus or []))
        if not skus:
            return _err("NO_ITEMS", "Specify which items to return (SKUs from get_order).")
        checked = state.eligibility.get(oid, {})
        unchecked = [s for s in skus if s not in checked]
        if unchecked:
            return _err(
                "ELIGIBILITY_NOT_CHECKED",
                f"Run check_return_eligibility for {oid} first. Not yet checked: {', '.join(unchecked)}.",
            )
        rejected = [s for s in skus if not checked[s]["eligible"]]
        if rejected:
            return _err(
                "ITEMS_NOT_ELIGIBLE",
                "These items did not pass the eligibility check and cannot be returned: "
                + "; ".join(f'{s} ({checked[s]["reason"]})' for s in rejected),
            )
        items = [i for i in order["items"] if i["sku"] in skus]
        refund = sum(policy.line_total_cents(i) for i in items)
        summary = (
            f"Return {len(items)} item{'s' if len(items) != 1 else ''} from order {oid}: "
            f"{', '.join(i['title'] for i in items)}. "
            f"Refund of {policy.money(refund)} to your original payment method within "
            f"{policy.SETTINGS.return_refund_timeline}. A prepaid return label will be emailed to you. "
            "Original shipping charges are not refunded."
        )
    elif action == "apply_promotion":
        checked = state.promo_checks.get(oid)
        if checked is None:
            return _err("PROMOTION_NOT_CHECKED", f"Run check_promotion for {oid} first.")
        if not checked["eligible"]:
            return _err("PROMOTION_NOT_ELIGIBLE", checked["reason"])
        skus = []
        refund = checked["discount_cents"]
        promo_code = checked["code"]
        summary = (
            f"Apply {promo_code} to order {oid}: {checked['reason']} "
            f"{policy.money(refund)} back to your original payment method within "
            f"{policy.SETTINGS.cancel_refund_timeline}."
        )
    else:
        return _err("UNKNOWN_ACTION", "action must be 'return', 'cancel' or 'apply_promotion'.")

    _supersede_pending(state, oid)
    proposal = Proposal(
        proposal_id=state.next_id("P"),
        action=action,
        order_id=oid,
        skus=skus,
        reason=reason,
        summary=summary,
        refund_cents=refund,
        created_turn=state.turn,
        promo_code=promo_code if action == "apply_promotion" else None,
    )
    state.proposals[proposal.proposal_id] = proposal
    return {
        "ok": True,
        "proposal_id": proposal.proposal_id,
        "summary": summary,
        "next_step": "Show the customer this summary and ask them to confirm. Nothing has been executed yet.",
    }


def confirm_action(ctx: ToolContext, proposal_id: str) -> dict:
    state = ctx.state
    p = state.proposals.get((proposal_id or "").strip().upper())
    if p is None:
        return _err("PROPOSAL_NOT_FOUND", "No proposal with that ID. Use propose_action first.")
    if p.status == "superseded":
        return _err("PROPOSAL_SUPERSEDED", "This proposal was replaced by a newer one. Confirm the newer proposal.")
    if p.status != "pending":
        return _err("PROPOSAL_ALREADY_CONFIRMED", "This proposal was already carried out.")
    if p.created_turn >= state.turn:
        return _err(
            "AWAITING_CUSTOMER_CONFIRMATION",
            "The customer has not replied to this proposal yet. Show them the summary and wait for their answer.",
        )

    order = _owned_order(ctx, p.order_id)
    if order is None:
        return _ORDER_NOT_FOUND

    # Re-check against live data: something may have changed since the proposal.
    if p.action == "cancel":
        check = policy.check_cancellation(order)
        if not check.cancellable:
            return _err("NOT_CANCELLABLE", check.reason)
        result = ctx.api.cancel_order(p.order_id, p.reason)
        record = {
            "action": "cancel",
            "order_id": p.order_id,
            "refund_id": result["refund"]["refund_id"],
            "refund": policy.money(result["refund"]["amount_cents"]),
            "refund_timeline": policy.SETTINGS.cancel_refund_timeline,
        }
    elif p.action == "apply_promotion":
        check = policy.check_promotion(order, p.promo_code, ctx.today)
        if not check.eligible:
            return _err("PROMOTION_NOT_ELIGIBLE", check.reason)
        result = ctx.api.apply_promotion(p.order_id, p.promo_code, check.discount_cents)
        state.promo_checks.pop(p.order_id, None)
        record = {
            "action": "apply_promotion",
            "order_id": p.order_id,
            "code": p.promo_code,
            "refund_id": result["refund"]["refund_id"],
            "refund": policy.money(result["refund"]["amount_cents"]),
            "refund_timeline": policy.SETTINGS.cancel_refund_timeline,
        }
    else:
        stale = [r for r in policy.check_return_eligibility(order, p.skus, ctx.today) if not r.eligible]
        if stale:
            return _err("ITEMS_NOT_ELIGIBLE", "; ".join(f"{r.sku}: {r.reason}" for r in stale))
        result = ctx.api.create_return(p.order_id, p.skus, p.reason)
        state.eligibility.pop(p.order_id, None)  # stale now
        record = {
            "action": "return",
            "order_id": p.order_id,
            "return_id": result["return_id"],
            "skus": p.skus,
            "refund": policy.money(result["refund_cents"]),
            "refund_timeline": policy.SETTINGS.return_refund_timeline,
            "label": "Prepaid return label emailed to the address on the account.",
        }

    p.status = "confirmed"
    state.completed_actions.append({**record, "proposal_id": p.proposal_id, "turn": state.turn})
    return {"ok": True, "done": True, **record}


PASSWORD_RESET_RESPONSE = {
    "ok": True,
    "message": (
        "If an account exists for that email, a password reset link has been sent. "
        "The link expires in 60 minutes. Ask the customer to check spam if it doesn't arrive."
    ),
}


def send_password_reset(ctx: ToolContext, email: str) -> dict:
    customer = ctx.api.lookup_customer(normalize_email(email))
    if customer:
        ctx.api.create_password_reset(customer["customer_id"])
        # The link goes to the account's current email, even if the customer typed an old one.
        ctx.state.outbox.append({"to": customer["email"], "type": "password_reset", "turn": ctx.state.turn})
    return dict(PASSWORD_RESET_RESPONSE)


def escalate_to_human(ctx: ToolContext, reason: str, summary: str) -> dict:
    state = ctx.state
    ticket = ctx.api.create_ticket(
        customer_id=state.verified_customer_id,
        order_id=state.selected_order_id if state.is_verified else None,
        priority="high" if state.verification_locked else "normal",
        subject=reason,
        summary=summary,
    )
    state.escalations.append(
        {"ticket_id": ticket["ticket_id"], "reason": reason, "summary": summary, "turn": state.turn}
    )
    result = {
        "ok": True,
        "ticket_id": ticket["ticket_id"],
        "message": "Handed off to the Bookly support team. A person will reply by email within 1 business day.",
    }
    if ticket["existing"]:
        result["note"] = "Added to the customer's existing open ticket instead of opening a second one."
    return result


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

HANDLERS: dict[str, Callable[..., dict]] = {
    "verify_customer": verify_customer,
    "get_order": get_order,
    "list_orders": list_orders,
    "track_shipment": track_shipment,
    "check_return_eligibility": check_return_eligibility,
    "check_promotion": check_promotion,
    "propose_action": propose_action,
    "confirm_action": confirm_action,
    "send_password_reset": send_password_reset,
    "escalate_to_human": escalate_to_human,
}

_REQUIRED_ARGS = {s["name"]: s["input_schema"].get("required", []) for s in TOOL_SCHEMAS}


def run_tool(ctx: ToolContext, name: str, args: dict) -> dict:
    """Single entry point the agent loop uses. Never raises for model mistakes."""
    handler = HANDLERS.get(name)
    if handler is None:
        return _err("UNKNOWN_TOOL", f"No tool named {name}.")
    args = args or {}
    missing = [a for a in _REQUIRED_ARGS[name] if a not in args]
    if missing:
        return _err("MISSING_ARGUMENTS", f"Missing: {', '.join(missing)}.")
    if name in REQUIRES_VERIFICATION and not ctx.state.is_verified:
        if ctx.state.verification_locked:
            return _err("VERIFICATION_LOCKED", "Verification is locked. Offer to escalate to a human agent.")
        return _err(
            "NOT_VERIFIED",
            "Verify the customer first. Ask for the email on the account and an order number, "
            "then call verify_customer.",
        )
    allowed = set(_REQUIRED_ARGS[name]) | set(next(s for s in TOOL_SCHEMAS if s["name"] == name)["input_schema"]["properties"])
    try:
        return handler(ctx, **{k: v for k, v in args.items() if k in allowed})
    except ApiError as e:
        # The backend refused or is down. Report it so the model can apologize or escalate.
        return _err(e.code if e.status in (404, 409, 422) else "BACKEND_ERROR", e.message)
