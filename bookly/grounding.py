"""Grounding check: every order ID, reference number, and dollar amount in a reply must have come from somewhere.

Somewhere means a tool result, the knowledge base, or something the customer typed. A reply that
says "$64.00" when the tools said "$60.00" goes back for one rewrite before the customer sees it.

It checks IDs and money only. Tone and general accuracy would need a judge or a person.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# What counts as a checkable fact: BK- (order), RMA- (return) and ESC- (ticket) numbers, and
# dollar amounts. Everything else in a reply is left to the prompt and the evals.
_ID = re.compile(r"\b(?:BK|RMA|ESC)-[\dA-Z-]*\d\b", re.IGNORECASE)
_MONEY = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})*|\d+)(?:\.(\d{2}))?")


def _cents(whole: str, frac: str | None) -> int:
    return int(whole.replace(",", "")) * 100 + int(frac or 0)


def extract_ids(text: str) -> set[str]:
    return {m.upper() for m in _ID.findall(text)}


def extract_amounts(text: str) -> set[int]:
    return {_cents(w, f) for w, f in _MONEY.findall(text)}


@dataclass
class GroundingResult:
    ok: bool
    unsupported_ids: list[str]
    unsupported_amounts: list[str]
    checked: list[str] = field(default_factory=list)  # every order/return ID and amount the reply mentioned

    def describe(self) -> str:
        parts = self.unsupported_ids + self.unsupported_amounts
        return ", ".join(parts)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "unsupported": self.unsupported_ids + self.unsupported_amounts, "checked": self.checked}


# Called from agent.py (line 368) on every draft reply. "sources" is the pile: the help
# pages, everything the customer typed, and every tool result. Anything in the reply that isn't in
# the pile sends the draft back for one rewrite. It guards against made-up numbers, not typos: a
# wrong order number the customer typed is in the pile, so it passes (and the tools reject it).
def check(reply: str, sources: list[str]) -> GroundingResult:
    """sources: every text the agent was allowed to draw facts from."""
    corpus = "\n".join(sources)
    seen_ids, seen_amounts = extract_ids(corpus), extract_amounts(corpus)
    reply_ids, reply_amounts = extract_ids(reply), extract_amounts(reply)
    # The whole check is subtraction: what the reply mentions, minus what the sources contain.
    bad_ids = sorted(reply_ids - seen_ids)
    bad_amounts = sorted(reply_amounts - seen_amounts)
    return GroundingResult(
        ok=not bad_ids and not bad_amounts,
        unsupported_ids=bad_ids,
        unsupported_amounts=[f"${c / 100:,.2f}" for c in bad_amounts],
        checked=sorted(reply_ids) + [f"${c / 100:,.2f}" for c in sorted(reply_amounts)],
    )
