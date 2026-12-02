"""Grounding check: every order ID, reference number and dollar amount in a reply must have come from somewhere.

"Somewhere" means a tool result, the knowledge base, or something the customer typed. A reply that
mentions "$64.00" when every tool said "$60.00" gets sent back for one revision before the customer sees it.

This is a cheap, deterministic backstop for the highest-stakes kind of hallucination (wrong money, wrong
order). It does not judge tone or general accuracy; that would need an LLM judge or human review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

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

    def describe(self) -> str:
        parts = self.unsupported_ids + self.unsupported_amounts
        return ", ".join(parts)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "unsupported": self.unsupported_ids + self.unsupported_amounts}


def check(reply: str, sources: list[str]) -> GroundingResult:
    """sources: every text the agent was allowed to draw facts from."""
    corpus = "\n".join(sources)
    seen_ids, seen_amounts = extract_ids(corpus), extract_amounts(corpus)
    bad_ids = sorted(extract_ids(reply) - seen_ids)
    bad_amounts = sorted(extract_amounts(reply) - seen_amounts)
    return GroundingResult(
        ok=not bad_ids and not bad_amounts,
        unsupported_ids=bad_ids,
        unsupported_amounts=[f"${c / 100:,.2f}" for c in bad_amounts],
    )
