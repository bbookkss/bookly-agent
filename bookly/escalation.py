"""When a chat should go to a person.

The rules are code. The thresholds and the phrase lists live in policy.toml, which CX edits.
A rule firing is a fact the trace records. The model is told to hand off; if it doesn't, the
loop does it anyway once the customer is verified (or once they've asked for a person).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from bookly import policy

# "change my address" / "wrong address" / the typo from a real chat ("wrogn address").
_ADDRESS = re.compile(
    r"address.{0,48}?(change|wrong|wrogn|incorrect|fix|redirect)"
    r"|(change|wrong|wrogn|incorrect|fix|redirect).{0,48}?address",
    re.IGNORECASE | re.DOTALL,
)
_FOLLOW_UP = re.compile(
    r"\b(still|again|any update|update on|following up|follow up|nobody|no one|"
    r"didn.?t hear|haven.?t heard|last time|already (contacted|told|asked|wrote))\b",
    re.IGNORECASE,
)
_ORDER = re.compile(r"\bBK[-\s]?(\d+)\b|\border\s+#?\s*(\d{3,})\b", re.IGNORECASE)

# These can hand off before we know who the customer is.
NO_IDENTITY_NEEDED = frozenset({"asked_for_human", "sustained_frustration"})


@dataclass(frozen=True)
class RuleHit:
    id: str
    why: str

    def to_dict(self) -> dict:
        return {"id": self.id, "why": self.why}


def orders_mentioned(text: str) -> set[str]:
    found = set()
    for a, b in _ORDER.findall(text or ""):
        found.add(f"BK-{a or b}")
    return found


def _overdue(ticket: dict, today: date) -> int:
    opened = policy.parse_date(ticket.get("created_at"))
    if opened is None:
        return 0
    return policy.business_days_between(opened, today)


def evaluate(
    text: str,
    today: date,
    *,
    selected_order_id: str | None,
    open_tickets: list[dict],
    frustration_score: int,
    created_here: set[str],
) -> list[RuleHit]:
    """Rules matched by this turn. Caller drops ones that already fired."""
    s = policy.SETTINGS
    hits: list[RuleHit] = []
    low = (text or "").lower()
    mentioned = orders_mentioned(text)
    if selected_order_id:
        mentioned.add(selected_order_id)

    for phrase in s.ask_for_human:
        if phrase in low:
            hits.append(RuleHit(
                "asked_for_human",
                f"The customer asked for a person ({phrase!r} is in what they wrote).",
            ))
            break

    if frustration_score >= s.frustration_turns:
        hits.append(RuleHit(
            "sustained_frustration",
            f"{frustration_score} messages matched a frustration phrase. "
            f"The threshold in policy.toml is {s.frustration_turns}.",
        ))

    if _ADDRESS.search(text or ""):
        hits.append(RuleHit(
            "cannot_change_address",
            "Changing a shipping address is not something the agent can do. "
            "The chat goes to a person, who can see the order.",
        ))

    for ticket in open_tickets:
        if ticket.get("status") != "open":
            continue
        if ticket.get("ticket_id") in created_here:
            continue
        order_id = ticket.get("order_id")
        about_this = bool(order_id and order_id in mentioned)
        age = _overdue(ticket, today)
        late = age >= s.follow_up_sla_business_days
        following_up = bool(_FOLLOW_UP.search(text or ""))
        if about_this and late:
            hits.append(RuleHit(
                "broken_promise",
                f"Ticket {ticket['ticket_id']} on {order_id} has been open since {ticket.get('created_at')} "
                f"({age} business days) with no follow-up. "
                f"The SLA in policy.toml is {s.follow_up_sla_business_days} business day(s). "
                "The resolution is a person joining this chat, not another promise to email.",
            ))
        elif about_this and (following_up or (order_id == selected_order_id and following_up)):
            hits.append(RuleHit(
                "repeat_contact",
                f"The customer is back about {order_id}, which already has open ticket {ticket['ticket_id']} "
                f"from {ticket.get('created_at')} ({ticket.get('subject')}).",
            ))
        elif about_this and order_id and order_id in orders_mentioned(text):
            # They named the order that already has an open ticket. That's a repeat even
            # without a follow-up phrase, as long as the ticket wasn't opened in this chat.
            hits.append(RuleHit(
                "repeat_contact",
                f"Open ticket {ticket['ticket_id']} is already on {order_id} "
                f"({ticket.get('subject')}, opened {ticket.get('created_at')}). "
                "A repeat contact on that ticket goes to a person.",
            ))

    # One hit per rule id. broken_promise wins over a duplicate repeat_contact on the same ticket.
    seen: set[str] = set()
    unique: list[RuleHit] = []
    for hit in hits:
        if hit.id in seen:
            continue
        # If both broken_promise and repeat_contact fired, keep both. They're different ids.
        seen.add(hit.id)
        unique.append(hit)
    if any(h.id == "broken_promise" for h in unique):
        # Repeat on the same overdue ticket is the same fact. Keep the stronger rule.
        unique = [h for h in unique if h.id != "repeat_contact"]
    return unique


def instruction(hits: list[RuleHit], verified: bool) -> str:
    """What the loop tells the model, mid-conversation, when a rule has just fired."""
    lines = ["Escalation rules fired:"]
    lines += [f"- {h.id}: {h.why}" for h in hits]
    ids = {h.id for h in hits}
    if ids <= {"cannot_change_address"} and not verified:
        lines.append(
            "You cannot change a shipping address. If you don't yet have the email and an order number, "
            "ask for both, verify, then call escalate_to_human. Do not tell them you changed it."
        )
    else:
        lines.append(
            "Call escalate_to_human before you reply. A teammate will join this chat and already has the summary, "
            "so the customer should not have to repeat themselves. Do not promise that someone will email later "
            "as the way this gets fixed."
        )
    lines.append(
        "If they want a written record, call send_conversation_record. It only goes to the email on the account. "
        "If they want an address to write to, use the support email from the knowledge base and cite the section. "
        "Do not invent one, and do not say you don't have one."
    )
    return "\n".join(lines)


def context_summary(state, model_summary: str) -> str:
    """What the human sees so they don't re-ask. Built by code from state, plus the model's note."""
    lines = []
    rules = list(getattr(state, "fired_rules", []) or [])
    if rules:
        lines.append("Rules that fired:")
        for rule in rules:
            lines.append(f"- {rule['id']}: {rule['why']}")
    if state.verified_email:
        who = state.verified_customer_id or "guest checkout"
        lines.append(f"Customer: {state.verified_email} ({who}).")
    if state.selected_order_id:
        lines.append(f"Order in focus: {state.selected_order_id}.")
    if state.completed_actions:
        done = ", ".join(f"{a['action']} {a.get('order_id', '')}".strip() for a in state.completed_actions)
        lines.append(f"Already done in this chat: {done}.")
    note = (model_summary or "").strip()
    if note:
        lines.append(note)
    return "\n".join(lines)
