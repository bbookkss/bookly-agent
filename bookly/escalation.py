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
# "it never came", "didn't arrive", "wasn't there", "missing", "stolen"...
NOT_RECEIVED = re.compile(
    r"\b(never (came|arrived|got (it|here)|showed( up)?|received)|did(n.?t| not) (arrive|come|get|receive|show)|"
    r"has(n.?t| not) (arrived|come|shown)|not (arrived|received|delivered)|wasn.?t there|missing|stolen|"
    r"never got)\b",
    re.IGNORECASE,
)
_ORDER = re.compile(r"\bBK[-\s]?(\d+)\b|\border\s+#?\s*(\d{3,})\b", re.IGNORECASE)

# These can hand off before we know who the customer is.
NO_IDENTITY_NEEDED = frozenset({"asked_for_human", "sustained_frustration"})


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _short_date(value: str | None) -> str:
    opened = policy.parse_date(value)
    if opened is None:
        return value or "an unknown date"
    return f"{_MONTHS[opened.month - 1]} {opened.day}"


def _whose(name: str | None) -> str:
    return f"{name}'s" if name else "The customer's"


@dataclass(frozen=True)
class RuleHit:
    id: str
    why: str
    sub: str = ""
    found: str = ""
    opened_on: str | None = None

    def to_dict(self) -> dict:
        data = {"id": self.id, "why": self.why}
        if self.sub:
            data["sub"] = self.sub
        if self.found:
            data["found"] = self.found
        if self.opened_on:
            data["opened_on"] = self.opened_on
        return data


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


# The five handoff rules, all plain code. agent.py runs them on every message, before Claude reads it
# (line 297) and again after every round of tools (line 351):
#   1. asked_for_human ........ they asked for a person (phrases in policy.toml)
#   2. sustained_frustration .. frustrated in too many messages (frustration_turns in policy.toml)
#   3. delivered_not_received . the order says delivered, they say it never came
#   4. broken_promise ......... an open ticket on this order is past the follow-up SLA
#   5. repeat_contact ......... they're back about an open ticket
# Claude is told to hand off. If it doesn't, agent.py does it anyway (line 384).
def evaluate(
    text: str,
    today: date,
    *,
    selected_order_id: str | None,
    open_tickets: list[dict],
    frustration_score: int,
    created_here: set[str],
    customer_name: str | None = None,
    delivered_orders: set[str] | None = None,
    recently_said_not_received: bool = False,
) -> list[RuleHit]:
    """Rules matched by this turn. Caller drops ones that already fired."""
    s = policy.SETTINGS
    hits: list[RuleHit] = []
    low = (text or "").lower()
    mentioned = orders_mentioned(text)
    if selected_order_id:
        mentioned.add(selected_order_id)
    whose = _whose(customer_name)

    # Rule 1.
    for phrase in s.ask_for_human:
        if phrase in low:
            hits.append(RuleHit(
                "asked_for_human",
                f"They asked to talk to a person. Their message matched {phrase!r}.",
                sub=f"Their message matched {phrase!r}.",
                found="Matched in the message they just sent.",
            ))
            break

    # Rule 2.
    if frustration_score >= s.frustration_turns:
        hits.append(RuleHit(
            "sustained_frustration",
            f"They've sounded frustrated in {frustration_score} messages in this chat. "
            f"Policy hands the chat over at {s.frustration_turns} (escalation.frustration_turns).",
            sub=f"Frustrated in {frustration_score} messages.",
            found="Counted from the frustrated messages in this chat.",
        ))

    # Rule 3.
    # The record says delivered, the customer says it never came. That's either a package lost or taken
    # after delivery, or a claim that isn't true. Either way a person checks before anything is refunded.
    disputed = sorted((mentioned | ({selected_order_id} if selected_order_id else set())) & (delivered_orders or set()))
    if disputed and (recently_said_not_received or NOT_RECEIVED.search(text or "")):
        oid = disputed[0]
        hits.append(RuleHit(
            "delivered_not_received",
            f"{oid} shows as delivered, but {(customer_name or 'the customer')} says it never arrived. It could have "
            "been lost or taken after delivery, or the claim may not be genuine, so a person needs to check before "
            "anything is refunded or reshipped.",
            sub=f"{oid} shows delivered; they say it never arrived.",
            found="The order record says delivered. Their message says it never came.",
        ))

    # Rules 4 and 5: open tickets from the customer's history, saved on the clipboard at verification.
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
        opened = ticket.get("created_at")
        when = _short_date(opened)
        ticket_id = ticket.get("ticket_id")
        if about_this and late:
            hits.append(RuleHit(
                "broken_promise",
                f"{whose} open request from {when} ({ticket_id}) has had no reply for {age} business days. "
                f"Policy allows {s.follow_up_sla_business_days} (support.follow_up_sla_business_days), "
                "so a person needs to step in.",
                sub=(
                    f"{whose} open request from {when} ({ticket_id}) has had no reply "
                    f"for {age} business days."
                ),
                opened_on=opened,
            ))
        elif about_this and following_up:
            hits.append(RuleHit(
                "repeat_contact",
                f"{whose} already waiting on open request {ticket_id} for {order_id}, from {when} "
                f"({ticket.get('subject')}). They're back about it, so a person needs to step in.",
                sub=f"Open request {ticket_id} on {order_id} from {when}.",
                opened_on=opened,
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
    if ids <= {"cannot_change_address"}:
        lines.append(
            "Never take or change an address in chat. If they aren't verified yet, ask for the email and an "
            "order number, and verify. If the order is still processing, call send_address_change_link: it emails "
            "a secure link to the email on the account, and no handoff is needed. If it has shipped, the carrier "
            "controls delivery: call escalate_to_human. Do not tell them you changed it."
        )
    else:
        lines.append(
            "Call escalate_to_human before you reply. A teammate will join this chat and already has the summary, "
            "so the customer should not have to repeat themselves. Do not promise that someone will email later "
            "as the way this gets fixed."
        )
    if "delivered_not_received" in ids:
        lines.append(
            "Say what the record shows (delivered, with the date) without arguing. Don't refund, reship or promise "
            "either. A teammate will look into it with the carrier."
        )
    if "broken_promise" in ids:
        lines.append(
            "In the same reply, offer what the teammate can do: ship a replacement, refund the order, "
            "or wait for the carrier trace. Say you can't do those yourself. Also offer to email a record of the chat."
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
            found = f" {rule['found']}" if rule.get("found") else ""
            lines.append(f"- {rule['id']}: {rule['why']}{found}")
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
