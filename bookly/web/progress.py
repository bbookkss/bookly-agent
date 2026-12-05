"""One-line status labels for the chat widget while the agent works.

The line comes from the tool Claude just asked for, so it doesn't need another model call.
While Claude is thinking, the widget shows a short bookstore line instead.
"""

from __future__ import annotations

import random

THINKING = [
    "Thumbing through the stacks…",
    "Turning a few pages…",
    "Checking the card catalog…",
    "Finding the right shelf…",
    "Skimming the fine print…",
    "Dog-earing the important bits…",
]


def _order(args: dict) -> str:
    return args.get("order_id") or "your order"


LABELS = {
    "verify_customer": lambda a: "Confirming it's you…",
    "list_orders": lambda a: "Pulling up your orders…",
    "get_order": lambda a: f"Looking up {_order(a)}…",
    "track_shipment": lambda a: f"Checking tracking for {_order(a)}…",
    "check_return_eligibility": lambda a: "Checking the return policy…",
    "check_promotion": lambda a: f"Checking {a.get('code') or 'the code'} against the promotion rules…",
    "propose_action": lambda a: {"cancel": "Writing up the cancellation…",
                                 "apply_promotion": "Working out your discount…"}.get(a.get("action"), "Writing up the return details…"),
    "confirm_action": lambda a: "Processing that now…",
    "send_password_reset": lambda a: "Sending a reset link…",
    "escalate_to_human": lambda a: "Bringing in our support team…",
    "send_address_change_link": lambda a: "Emailing you a secure address link…",
    "email_tracking_number": lambda a: "Emailing you the tracking number…",
    "get_return_status": lambda a: "Checking the return…",
    "send_conversation_record": lambda a: "Emailing you a copy…",
}


def label(event: dict, rng: random.Random | None = None) -> str | None:
    """The status line for a trace event, or None if this event shouldn't change it."""
    rng = rng or random
    kind = event.get("type")
    if kind == "turn":
        return rng.choice(THINKING)
    if kind == "model_call":
        requests = event.get("tool_requests") or []
        names = [LABELS.get(r["name"], lambda a: "Working on it…")(r.get("input") or {}) for r in requests]
        if not names:
            return None  # Claude is writing the reply; keep the current line
        return names[0] if len(names) == 1 else f"{names[0].rstrip('…')} and {len(names) - 1} more…"
    if kind == "tool_call":
        return rng.choice(THINKING)  # results are back; Claude reads them next
    if kind == "grounding" and not event.get("ok"):
        return "Double-checking the details…"
    return None
