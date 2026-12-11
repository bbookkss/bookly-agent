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

from bookly import escalation, policy
from bookly.client import BooklyClient
from bookly.errors import ApiError
from bookly.state import ConversationState, Proposal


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

# What Claude sees: the menu of 15 tools. Inputs are deliberately thin: Claude says which
# order and what it wants. No tool takes a customer ID or a dollar amount; code fills those in.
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
            "proposal_id and a summary. The customer sees that summary in a review card, so don't repeat it: say in one "
            "short line what you're proposing and ask them to confirm. A proposal stands only for their next message: if "
            "they reply with something else, answer that and don't ask about it again; propose again if they come back to it. "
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
    {
        "name": "send_address_change_link",
        "description": (
            "Email the verified customer a secure link to change the shipping address on an order that is still "
            "processing. The link goes only to the email on the account; the address is never read or changed in "
            "chat. Use this when they want to change or fix a shipping address. If the order has shipped, this "
            "refuses: the carrier controls delivery, so hand off to a person with escalate_to_human."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"order_id": _ORDER_ID},
            "required": ["order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "email_tracking_number",
        "description": (
            "Email the tracking number for a shipped order to the email on the verified customer's account. "
            "Tracking numbers are never shown in chat, because a tracking number can reveal the delivery address. "
            "Use this when they ask for the tracking number or a tracking link."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"order_id": _ORDER_ID},
            "required": ["order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_return_status",
        "description": (
            "Look up a return the verified customer already has, by its RMA number (for example RMA-5001-1). "
            "Use this when they ask how a return is going. Someone else's return looks the same as a missing one."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "return_id": {"type": "string", "description": "Return number, for example RMA-1002-1."},
            },
            "required": ["return_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "send_conversation_record",
        "description": (
            "Email the verified customer a written record of this chat. It goes only to the email on the account, "
            "never to an address they type, and it is linked to their support ticket. Use this when they ask for "
            "a copy, a record, or an email of the conversation. There is no email argument."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "description": "Short record of what was discussed and what happens next, with no tracking numbers.",
                },
            },
            "required": ["summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "note_handoff_choice",
        "description": (
            "Write down what the customer wants the teammate to do, while a handoff is waiting and nobody "
            "has joined yet. choice is replacement, refund, or trace. This does not ship, refund, or trace "
            "anything. A teammate does that."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "choice": {
                    "type": "string",
                    "enum": ["replacement", "refund", "trace"],
                    "description": "replacement, refund, or trace.",
                },
            },
            "required": ["choice"],
            "additionalProperties": False,
        },
    },
]

# Tools that touch customer data and therefore require verification.
# Identity: run_tool checks this list once, before any handler runs, so no single tool
# can forget to ask whether the customer is verified.
REQUIRES_VERIFICATION = frozenset(
    {"get_order", "list_orders", "track_shipment", "check_return_eligibility", "check_promotion",
     "propose_action", "confirm_action", "send_address_change_link", "email_tracking_number", "get_return_status",
     "send_conversation_record"}
)

_TRACKING = re.compile(r"\b1Z[0-9A-Z]{16}\b|\b\d{20,22}\b|\b\d{12,15}\b")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# Errors go back to Claude as a short code plus a plain instruction (e.g. ORDER_NOT_FOUND),
# so it recovers in the conversation instead of breaking.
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


# Identity: an order counts only if it belongs to the customer verify_customer wrote on the
# clipboard (ctx.state). Who the customer is never comes from anything Claude passes in.
def _owns(state: ConversationState, order: dict) -> bool:
    if state.verified_customer_id:
        return order["customer_id"] == state.verified_customer_id
    return state.verified_guest_order == order["order_id"]


# Used by almost every tool. Someone else's order comes back as None, which the tool turns
# into ORDER_NOT_FOUND: exactly the answer a made-up order number gets.
def _owned_order(ctx: ToolContext, order_id: str) -> dict | None:
    order_id = normalize_order_id(order_id)
    # Check ownership on the cheap order record before fetching shipping and returns.
    head = ctx.api.get_order(order_id)
    if head is None or not _owns(ctx.state, head):
        return None
    ctx.state.order_status[order_id] = head["status"]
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


# Privacy: always False. Tracking numbers and scan locations can give away a home address,
# so they never appear in chat. The number only goes to the account email (email_tracking_number).
def _tracking_released(state: ConversationState, order_id: str) -> bool:
    # Never in chat: a tracking number pasted into a carrier's site can reveal the delivery address,
    # and so can scan locations. The number goes only by email (email_tracking_number).
    return False


def _hold_tracking(state: ConversationState, order_id: str, tracking_number: str | None) -> None:
    # The ZIP step-up was removed: tracking is shared after verification. Kept as a no-op hook.
    return


# Leftover from the removed ZIP check: currently returns the text unchanged.
def _redact(text: str, state: ConversationState) -> str:
    """No redaction since the ZIP step-up was removed. Kept so callers don't change."""
    return text or ""


def _public_event(event: dict, released: bool) -> dict:
    if released:
        return event
    code = event.get("code")
    description = event.get("description") or ""
    if code in ("delivered", "out_for_delivery"):
        description = "Delivered" if code == "delivered" else "Out for delivery"
    elif event.get("location"):
        description = description.replace(event["location"], "").rstrip(" ,-")
    return {"occurred_at": event.get("occurred_at"), "code": code, "description": description}


def _ticket_view(ticket: dict, today: date) -> dict:
    opened = policy.parse_date(ticket.get("created_at"))
    age = policy.business_days_between(opened, today) if opened else 0
    # The free-text summary is for the human. It can contain a tracking number from an earlier handoff.
    return {
        "ticket_id": ticket["ticket_id"],
        "order_id": ticket.get("order_id"),
        "status": ticket["status"],
        "priority": ticket["priority"],
        "created_at": ticket["created_at"],
        "subject": ticket["subject"],
        "business_days_open": age,
        "follow_up_overdue": age >= policy.SETTINGS.follow_up_sla_business_days,
    }


def _order_view(order: dict, today: date, release: bool = False) -> dict:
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
        "tracking_number": order["tracking_number"] if release else None,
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


# Every handler has the same shape:
#   1. the inputs Claude sent (kept thin),
#   2. helpers and Bookly API calls through ctx.api,
#   3. policy.py decides anything about money or eligibility,
#   4. a trimmed result goes back to Claude, never the raw records.
# ctx is the toolbox each handler gets: ctx.api (the API client in client.py), ctx.state (the
# chat's clipboard in state.py, written only by code) and ctx.today (the date, from config.py).
#
# Identity: the only place the clipboard learns who the customer is. The proof is that the
# email and the order number belong to the same account.
def verify_customer(ctx: ToolContext, email: str, order_id: str) -> dict:
    state = ctx.state
    email = normalize_email(email)
    order_id = normalize_order_id(order_id)

    # One customer per chat: once verified, the identity can't be switched mid-conversation.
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
        remaining = policy.SETTINGS.verify_attempts - state.failed_verifications
        # Same message whether the order is missing or the email is wrong: no hint about which.
        return _err(
            "VERIFICATION_FAILED",
            "That email and order number don't match our records. "
            f"{remaining} attempt(s) left before this chat locks. "
            "Ask the customer to check both values. Do not tell them how many attempts are left, "
            "and do not say which of the two was wrong.",
        )

    # Written by code, never by Claude. Every later tool reads who the customer is from here.
    state.verified_email = email
    state.selected_order_id = order_id
    state.order_status[order_id] = order["status"]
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
    state.customer_first_name = customer["name"].split(" ")[0]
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
    state.open_tickets = open_tickets
    if open_tickets:
        # Subject and age only. The stored summary can carry a tracking number from an earlier handoff,
        # and an unrelated ticket should not be recited back unprompted.
        result["open_tickets"] = [_ticket_view(t, ctx.today) for t in open_tickets]
        result["ticket_note"] = (
            "Mention an open ticket only when it is about the order and the problem the customer just raised. "
            "Do not bring up other orders or other requests."
        )
    return result


def get_order(ctx: ToolContext, order_id: str) -> dict:
    order = _owned_order(ctx, order_id)
    if order is None:
        return _ORDER_NOT_FOUND
    ctx.state.selected_order_id = order["order_id"]
    release = _tracking_released(ctx.state, order["order_id"])
    _hold_tracking(ctx.state, order["order_id"], order.get("tracking_number"))
    # Claude gets answers, not raw dates: _order_view works out the return window, lateness and
    # whether it can still be cancelled, so the model never does date math.
    return {"ok": True, "order": _order_view(order, ctx.today, release)}


def list_orders(ctx: ToolContext) -> dict:
    state = ctx.state
    # Identity: the customer ID comes from the clipboard, not from Claude, so
    # "list my mom's orders, her ID is C-1042" has nothing to work with.
    if state.verified_customer_id:
        orders = ctx.api.list_orders(state.verified_customer_id)
    else:  # guest: only the one order they proved
        order = ctx.api.get_order(state.verified_guest_order)
        orders = [order] if order else []
    for o in orders:
        state.order_status[o["order_id"]] = o["status"]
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
    # Always False (see _tracking_released): the number and scan locations stay out of chat.
    release = _tracking_released(ctx.state, order["order_id"])
    _hold_tracking(ctx.state, order["order_id"], shipment.get("tracking_number"))
    events = [_public_event(e, release) for e in shipment["events"][:10]]
    result = {
        "ok": True,
        "order_id": order["order_id"],
        "shipped": True,
        "carrier": shipment["carrier"],
        "tracking_number": shipment["tracking_number"] if release else None,
        "status": shipment["status"],
        "estimated_delivery": shipment["estimated_delivery"],
        "delivered_at": shipment["delivered_at"],
        "latest_event": events[0] if events else None,
        "events": events,
        "computed": {
            "today": ctx.today.isoformat(),
            "business_days_late": policy.business_days_late(dated, ctx.today),
            "significantly_late": policy.is_significantly_late(dated, ctx.today),
        },
    }
    return result


def check_return_eligibility(ctx: ToolContext, order_id: str, skus: list[str]) -> dict:
    order = _owned_order(ctx, order_id)
    if order is None:
        return _ORDER_NOT_FOUND
    # Policy decides, not Claude: policy.py applies the rules from policy.toml (no API call there).
    # The result is saved on the clipboard, and propose_action requires it before offering a return.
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
    # Only checks: policy.py decides whether the code applies and how much. Nothing changes
    # until confirm_action.
    result = policy.check_promotion(order, code, ctx.today)
    ctx.state.selected_order_id = order["order_id"]
    ctx.state.promo_checks[order["order_id"]] = {
        **result.to_dict(), "code": (code or "").strip().upper(), "discount_cents": result.discount_cents,
    }
    return {"ok": True, "order_id": order["order_id"], "code": (code or "").strip().upper(), **result.to_dict()}


# Security: only one live offer per order. A new offer crosses out the old one, so a later
# "yes" can't land on an offer the customer already moved past.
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
        # The prompt asks Claude to check eligibility first; this enforces it. No saved check from
        # check_return_eligibility means no return offer.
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

    # Security: this is an offer, nothing more. No API call changes anything here. The offer is
    # stamped with the current turn (created_turn) so confirm_action can tell whether the
    # customer has replied since.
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


# Security: the only tool that changes an order. Everything before the API call is a check.
def confirm_action(ctx: ToolContext, proposal_id: str) -> dict:
    state = ctx.state
    p = state.proposals.get((proposal_id or "").strip().upper())
    if p is None:
        return _err("PROPOSAL_NOT_FOUND", "No proposal with that ID. Use propose_action first.")
    if p.status == "superseded":
        return _err("PROPOSAL_SUPERSEDED", "This proposal was replaced by a newer one. Confirm the newer proposal.")
    if p.status == "expired":
        return _err("PROPOSAL_EXPIRED", "The customer didn't confirm this when it was offered. Propose it again if they still want it.")
    if p.status != "pending":
        return _err("PROPOSAL_ALREADY_CONFIRMED", "This proposal was already carried out.")
    # Turns: state.turn goes up once per customer message (begin_turn in state.py). The offer must
    # be stamped with an earlier turn, meaning the customer has replied since it was shown. This
    # blocks offer-and-confirm in one breath, and a "yes, I confirm" tucked into the first request.
    # Known gap: code knows they replied, not that the reply was a yes. Next step: a confirm button.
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
        # Re-run the rules on today's data for exactly the offered books. If any no longer pass
        # (window closed, already returned), refuse; Claude has to make a fresh offer.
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
    # Security: the same reply whether or not the account exists, so the agent can't be used to
    # find out who has an account. The link goes only to the email on the account.
    customer = ctx.api.lookup_customer(normalize_email(email))
    if customer:
        ctx.api.create_password_reset(customer["customer_id"])
        # The link goes to the account's current email, even if the customer typed an old one.
        ctx.state.outbox.append({"to": customer["email"], "type": "password_reset", "turn": ctx.state.turn})
    return dict(PASSWORD_RESET_RESPONSE)


def email_tracking_number(ctx: ToolContext, order_id: str) -> dict:
    """Mocked: records an email in the outbox. The tracking number itself never enters the chat."""
    state = ctx.state
    order = _owned_order(ctx, order_id)
    if order is None:
        return _ORDER_NOT_FOUND
    state.selected_order_id = order["order_id"]
    if not order.get("tracking_number"):
        return _err("NO_TRACKING", f"{order['order_id']} hasn't shipped yet, so there's no tracking number. Say so.")
    to = _email_on_file(ctx)
    if not to:
        return _err("NOT_VERIFIED", "Verify the customer first. Tracking only goes to the email on the account.")
    # Privacy: sensitive details go only to the email on the account, never into chat.
    # Emails are simulated in the demo: they land in state.outbox.
    state.outbox.append({"to": to, "type": "tracking_number", "order_id": order["order_id"], "turn": state.turn})
    return {
        "ok": True,
        "sent": True,
        "order_id": order["order_id"],
        "sent_to": _mask_email(to),
        "message": (
            f"Emailed the tracking number for {order['order_id']} to the email on the account ({_mask_email(to)}). "
            "Tell them that. Never write a tracking number in chat."
        ),
    }


def send_address_change_link(ctx: ToolContext, order_id: str) -> dict:
    """Mocked: records an email in the outbox. The address itself never enters the chat."""
    state = ctx.state
    order = _owned_order(ctx, order_id)
    if order is None:
        return _ORDER_NOT_FOUND
    state.selected_order_id = order["order_id"]
    # Privacy: addresses never go through chat. Before shipping, a secure link goes to the account
    # email. After shipping the carrier has the package, so a person handles it.
    if order["status"] != "processing":
        return _err(
            "ADDRESS_LOCKED",
            f"{order['order_id']} is {order['status']}, so the carrier has it and the address can't be changed here. "
            "Tell the customer that, and offer a teammate who can ask the carrier to redirect it. Call "
            "escalate_to_human only if they want that.",
        )
    to = _email_on_file(ctx)
    if not to:
        return _err("NOT_VERIFIED", "Verify the customer first. The link only goes to the email on the account.")
    state.outbox.append({"to": to, "type": "address_change_link", "order_id": order["order_id"], "turn": state.turn})
    # The request is handled, so the address rule no longer needs a person.
    state.pending_rules = [r for r in state.pending_rules if r["id"] != "cannot_change_address"]
    return {
        "ok": True,
        "sent": True,
        "order_id": order["order_id"],
        "sent_to": _mask_email(to),
        "message": (
            f"Emailed a secure link to change the shipping address on {order['order_id']} to the email on the "
            f"account ({_mask_email(to)}). They change it there, privately, and get a confirmation email once it's "
            "updated. Tell them that. Don't ask for the new address in chat, and don't hand off."
        ),
    }


def _email_on_file(ctx: ToolContext) -> str | None:
    state = ctx.state
    if state.verified_customer_id:
        customer = ctx.api.get_customer(state.verified_customer_id)
        return customer["email"] if customer else None
    if state.verified_guest_order:
        order = ctx.api.get_order(state.verified_guest_order)
        return order["email_at_purchase"] if order else None
    return None


def confirm_shipping_zip(ctx: ToolContext, order_id: str, postal_code: str) -> dict:
    state = ctx.state
    if state.postal_locked:
        return _err(
            "POSTAL_LOCKED",
            "Too many wrong ZIP codes. Do not try again and do not share a tracking number. "
            "Offer to escalate to a person.",
        )
    order_id = normalize_order_id(order_id)
    head = ctx.api.get_order(order_id)
    if head is None or not _owns(state, head):
        return _ORDER_NOT_FOUND
    try:
        checked = ctx.api.confirm_postal(order_id, postal_code)
    except ApiError as e:
        if e.status == 404:
            return _err("NO_DESTINATION", "No shipping ZIP is on file for that order. Offer to escalate.")
        raise
    if checked["match"]:
        if order_id not in state.postal_verified:
            state.postal_verified.append(order_id)
        if state.zip_challenge == order_id:
            state.zip_challenge = None
        return {
            "ok": True,
            "order_id": order_id,
            "postal_confirmed": True,
            "next_step": (
                "The ZIP matches. Call get_order or track_shipment again. "
                "You may now share the tracking number and scan locations for this order."
            ),
        }
    state.failed_postal += 1
    if state.failed_postal >= policy.SETTINGS.postal_attempts:
        state.postal_locked = True
        state.zip_challenge = None
        return _err(
            "POSTAL_LOCKED",
            "Too many wrong ZIP codes. Do not try again and do not share a tracking number. "
            "Offer to escalate to a person.",
        )
    return _err(
        "POSTAL_MISMATCH",
        "That ZIP doesn't match the shipping address on the order. "
        "Ask the customer to check the ZIP from their confirmation. "
        "Do not say how many tries are left, and do not share a tracking number.",
    )


def _normalize_return_id(value: str) -> str:
    v = (value or "").strip().upper().replace(" ", "")
    m = re.fullmatch(r"(?:RMA-?)?(\d+)-(\d+)", v)
    return f"RMA-{m.group(1)}-{m.group(2)}" if m else v


def get_return_status(ctx: ToolContext, return_id: str) -> dict:
    return_id = _normalize_return_id(return_id)
    record = ctx.api.get_return(return_id)
    # Missing and someone else's return look the same.
    if record is None:
        return _err(
            "RETURN_NOT_FOUND",
            "No return with that number on this customer's account. Ask them to check the return number.",
        )
    order = _owned_order(ctx, record["order_id"])
    if order is None:
        return _err(
            "RETURN_NOT_FOUND",
            "No return with that number on this customer's account. Ask them to check the return number.",
        )
    titles = {i["sku"]: i["title"] for i in order["items"]}
    prices = {i["sku"]: policy.line_total_cents(i) for i in order["items"]}
    items = [
        {"sku": i["sku"], "title": titles.get(i["sku"]), "qty": i["qty"], "refund": policy.money(prices.get(i["sku"], 0))}
        for i in record["items"]
    ]
    detail = {
        "authorized": "Return authorized. The prepaid label was emailed. We're waiting for the package.",
        "received": "We have the package."
        + (f" It arrived on {record['received_at']}." if record.get("received_at") else ""),
        "refunded": "The refund has been issued to the original payment method.",
    }.get(record["status"], record["status"])
    ctx.state.selected_order_id = order["order_id"]
    return {
        "ok": True,
        "return_id": record["return_id"],
        "order_id": order["order_id"],
        "status": record["status"],
        "status_detail": detail,
        "created_at": record["created_at"],
        "received_at": record.get("received_at"),
        "items": items,
        "refund": policy.money(sum(prices.get(i["sku"], 0) for i in record["items"])),
        "refund_timeline": policy.SETTINGS.return_refund_timeline,
    }


def send_conversation_record(ctx: ToolContext, summary: str) -> dict:
    state = ctx.state
    already = next((m for m in state.outbox if m["type"] == "conversation_record"), None)
    if already:
        return {
            "ok": True,
            "already_sent": True,
            "ticket_id": already.get("ticket_id"),
            "message": (
                f"A record was already sent to the email on the account, linked to {already.get('ticket_id')}. "
                "Tell the customer that. Do not ask which address to use."
            ),
        }
    to = _email_on_file(ctx)
    if not to:
        return _err("NOT_VERIFIED", "Verify the customer first. The record only goes to the email on the account.")
    safe = _redact(summary or "", state)
    body = escalation.context_summary(state, safe)
    has_open = any(
        t.get("status") == "open" and t.get("order_id") == state.selected_order_id for t in state.open_tickets
    ) or bool(state.escalations)
    ticket = ctx.api.create_ticket(
        customer_id=state.verified_customer_id,
        order_id=state.selected_order_id,
        priority="normal",
        subject="Conversation record",
        summary=body,
        status="open" if has_open else "closed",
    )
    state.outbox.append({
        "to": to,
        "type": "conversation_record",
        "ticket_id": ticket["ticket_id"],
        "turn": state.turn,
    })
    return {
        "ok": True,
        "sent": True,
        "ticket_id": ticket["ticket_id"],
        "message": (
            f"Sent a written record to the email on the account ({_mask_email(to)}), "
            f"linked to ticket {ticket['ticket_id']}. "
            "Do not ask which email to use."
        ),
    }


_CHOICE_LABEL = {
    "replacement": "ship a replacement",
    "refund": "refund the order",
    "trace": "wait for the carrier trace",
}


def note_handoff_choice(ctx: ToolContext, choice: str) -> dict:
    """Record what the customer wants the teammate to do. Does not ship, refund, or trace anything."""
    state = ctx.state
    handoff = state.handoff or {}
    if handoff.get("status") != "waiting":
        return _err("NO_HANDOFF", "There is no handoff waiting for a teammate. Don't note a choice.")
    choice = (choice or "").strip().lower()
    label = _CHOICE_LABEL.get(choice)
    if not label:
        return _err("UNKNOWN_CHOICE", "choice must be replacement, refund, or trace.")
    if handoff.get("preference") == choice:
        who = state.customer_first_name
        poss = f"{who}'s" if who else "the customer's"
        return {
            "ok": True,
            "choice": choice,
            "already_noted": True,
            "first_name": who,
            "line": f"Noted {poss} choice ({choice}) on the handoff for the teammate.",
        }
    line = f"Customer asked the teammate to {label}."
    summary = (handoff.get("summary") or "").rstrip()
    handoff["summary"] = f"{summary}\n{line}" if summary else line
    handoff["preference"] = choice
    state.handoff = handoff
    if state.verified_customer_id and state.selected_order_id:
        ctx.api.create_ticket(
            customer_id=state.verified_customer_id,
            order_id=state.selected_order_id,
            priority="normal",
            subject="What the customer wants the teammate to do",
            summary=line,
        )
    who = state.customer_first_name
    poss = f"{who}'s" if who else "the customer's"
    return {
        "ok": True,
        "choice": choice,
        "first_name": who,
        "line": f"Noted {poss} choice ({choice}) on the handoff for the teammate.",
        "message": (
            f"Noted. Tell them a teammate will {label}. You have not done it yourself."
        ),
    }


def escalate_to_human(ctx: ToolContext, reason: str, summary: str) -> dict:
    state = ctx.state
    # Handoff: opens (or reuses) a ticket with Claude's summary, then marks the chat as handed off.
    # From then on run_tool refuses actions, so the agent can't act while a person takes over.
    summary = escalation.context_summary(state, _redact(summary, state))
    ticket = ctx.api.create_ticket(
        customer_id=state.verified_customer_id,
        order_id=state.selected_order_id if state.is_verified else None,
        priority="high" if state.verification_locked or state.fired_rules else "normal",
        subject=reason,
        summary=summary,
    )
    rules = [{"id": r["id"], "why": r["why"]} for r in state.fired_rules]
    state.escalations.append({
        "ticket_id": ticket["ticket_id"],
        "reason": reason,
        "summary": summary,
        "turn": state.turn,
        "rules": rules,
    })
    state.pending_rules.clear()
    state.zip_challenge = None
    if not state.handoff or state.handoff.get("status") != "active":
        state.handoff = {
            "status": "waiting",
            "ticket_id": ticket["ticket_id"],
            "rules": rules,
            "summary": summary,
            "agent_name": None,
        }
    result = {
        "ok": True,
        "ticket_id": ticket["ticket_id"],
        "rules": rules,
        "context_summary": summary,
        "message": (
            "A teammate will join this chat and can already see the summary. "
            "Tell the customer that, in plain words. Do not say a later email is how this gets fixed. "
            "If they want a copy, call send_conversation_record. "
            "If they want an address to write to, use the support email from the knowledge base."
        ),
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
    "send_address_change_link": send_address_change_link,
    "email_tracking_number": email_tracking_number,
    "get_return_status": get_return_status,
    "send_conversation_record": send_conversation_record,
    "note_handoff_choice": note_handoff_choice,
}

# While a handoff exists, the model may only note a choice or email a record.
# Returns, cancels, and tracking stay with the teammate.
_ALLOWED_DURING_HANDOFF = frozenset({
    "send_conversation_record", "note_handoff_choice",
})

_REQUIRED_ARGS = {s["name"]: s["input_schema"].get("required", []) for s in TOOL_SCHEMAS}


# The one doorway every tool call goes through, before any handler runs. Unknown tool, missing
# inputs, a handoff in progress, or an unverified customer: any "no" returns an error code
# to Claude and the handler never runs.
def run_tool(ctx: ToolContext, name: str, args: dict) -> dict:
    """Single entry point the agent loop uses. Never raises for model mistakes."""
    handler = HANDLERS.get(name)
    if handler is None:
        return _err("UNKNOWN_TOOL", f"No tool named {name}.")
    args = args or {}
    missing = [a for a in _REQUIRED_ARGS[name] if a not in args]
    if missing:
        return _err("MISSING_ARGUMENTS", f"Missing: {', '.join(missing)}.")
    if ctx.state.handoff and name not in _ALLOWED_DURING_HANDOFF:
        if ctx.state.handoff.get("status") == "active":
            return _err("HANDOFF_ACTIVE", "A teammate has this chat. Don't take any action.")
        return _err(
            "HANDOFF_WAITING",
            "A teammate is joining. You can note what the customer wants or email a record. "
            "You cannot start a return, cancel an order, or share tracking.",
        )
    # Identity, checked once for every tool: no verified customer, no customer data.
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
