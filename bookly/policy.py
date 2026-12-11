"""Deterministic business rules.

Anything that decides money or account outcomes lives here, not in the prompt. The model never does
date math or eligibility reasoning itself; it reads the results of these functions.

Policy *values* (return window, late threshold, refund timelines) come from bookly/policy.toml, which
the CX team owns. Policy *logic* and safe limits on those values live here, owned by engineering.
"""

from __future__ import annotations

import re

import tomllib
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

# How the 30 gets from policy.toml into the code, in four steps:
#   1. POLICY_PATH (just below) is the file's address: "policy.toml, in the same folder as me".
#      __file__ is policy.py itself, and .parent is the bookly/ folder it sits in.
#   2. PolicySettings.load (line 135) opens that file and turns its text into a dictionary.
#   3. from_dict (line 68) copies each value into one settings object and checks it's safe.
#   4. SETTINGS = ... (line 166) runs all of that once, when this file is first imported.
# From then on every rule just reads SETTINGS. SETTINGS.return_window_days is the 30.
POLICY_PATH = Path(__file__).parent / "policy.toml"
KNOWN_FORMATS = frozenset({"hardcover", "paperback", "ebook", "audiobook"})
# System fact, not a CX setting: once a parcel ships, the warehouse can't pull it back.
CANCELLABLE_STATUSES = frozenset({"processing"})


class PolicyConfigError(ValueError):
    pass


def _phrases(name: str, value) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x.strip() for x in value):
        raise PolicyConfigError(f"{name} must be a non-empty list of phrases")
    return tuple(x.strip().lower() for x in value)


# Policy decides: every number CX can change, read from policy.toml. CX edits the values, and code
# checks they're within safe limits (from_dict below), so a typo can't set a 900-day return window.
@dataclass(frozen=True)
class PolicySettings:
    return_window_days: int
    non_returnable_formats: frozenset[str]
    return_refund_timeline: str
    cancel_refund_timeline: str
    late_threshold_business_days: int
    promo_code: str
    promo_percent_off: int
    promo_starts_on: date
    promo_ends_on: date
    promo_minimum_order_cents: int
    promo_apply_within_days: int
    support_email: str
    follow_up_sla_business_days: int
    verify_attempts: int
    postal_attempts: int
    frustration_turns: int
    ask_for_human: tuple[str, ...]
    frustration_phrases: tuple[str, ...]

    # Step 3. "raw" is policy.toml as a dictionary, so raw["returns"]["window_days"] is the 30 from
    # the [returns] section. "cls" just means "this class" (PolicySettings), so cls(...) builds the object.
    @classmethod
    def from_dict(cls, raw: dict) -> "PolicySettings":
        """Parse and validate. CX can change values, but only within limits code considers safe."""
        try:
            s = cls(
                # [returns] window_days = 30 in policy.toml lands here.
                return_window_days=raw["returns"]["window_days"],
                non_returnable_formats=frozenset(raw["returns"]["non_returnable_formats"]),
                return_refund_timeline=raw["returns"]["refund_timeline"],
                cancel_refund_timeline=raw["cancellations"]["refund_timeline"],
                late_threshold_business_days=raw["shipping"]["late_threshold_business_days"],
                promo_code=str(raw["promotion"]["code"]).strip().upper(),
                promo_percent_off=raw["promotion"]["percent_off"],
                promo_starts_on=raw["promotion"]["starts_on"],
                promo_ends_on=raw["promotion"]["ends_on"],
                promo_minimum_order_cents=round(raw["promotion"]["minimum_order_dollars"] * 100),
                promo_apply_within_days=raw["promotion"]["apply_within_days"],
                support_email=str(raw["support"]["email"]).strip(),
                follow_up_sla_business_days=raw["support"]["follow_up_sla_business_days"],
                verify_attempts=raw["escalation"]["verify_attempts"],
                postal_attempts=raw["escalation"]["postal_attempts"],
                frustration_turns=raw["escalation"]["frustration_turns"],
                ask_for_human=_phrases("escalation.ask_for_human", raw["escalation"]["ask_for_human"]),
                frustration_phrases=_phrases("escalation.frustration", raw["escalation"]["frustration"]),
            )
        # A setting missing from policy.toml stops loading with a clear message instead of guessing.
        except KeyError as e:
            raise PolicyConfigError(f"policy.toml is missing setting {e}") from None

        # The safety rails. Each number has to be a whole number inside a range engineering picked:
        # bounded_int("returns.window_days", ..., 0, 365) means 0 to 365 days. A 900 or a -5 typed into
        # policy.toml fails right here, so a typo never reaches a customer.
        def bounded_int(name: str, value, lo: int, hi: int) -> None:
            if type(value) is not int or not lo <= value <= hi:
                raise PolicyConfigError(f"{name} must be a whole number from {lo} to {hi}, got {value!r}")

        bounded_int("returns.window_days", s.return_window_days, 0, 365)
        bounded_int("shipping.late_threshold_business_days", s.late_threshold_business_days, 1, 30)
        bounded_int("promotion.percent_off", s.promo_percent_off, 1, 50)
        bounded_int("promotion.apply_within_days", s.promo_apply_within_days, 0, 30)
        bounded_int("support.follow_up_sla_business_days", s.follow_up_sla_business_days, 1, 10)
        bounded_int("escalation.verify_attempts", s.verify_attempts, 1, 5)
        bounded_int("escalation.postal_attempts", s.postal_attempts, 1, 5)
        bounded_int("escalation.frustration_turns", s.frustration_turns, 1, 5)
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", s.support_email):
            raise PolicyConfigError(f"support.email must look like an email address, got {s.support_email!r}")
        if not (isinstance(s.promo_starts_on, date) and isinstance(s.promo_ends_on, date)):
            raise PolicyConfigError("promotion.starts_on and ends_on must be dates like 2026-11-27")
        if s.promo_starts_on > s.promo_ends_on:
            raise PolicyConfigError("promotion.starts_on must be on or before ends_on")
        if not re.fullmatch(r"[A-Z0-9]{3,20}", s.promo_code):
            raise PolicyConfigError(f"promotion.code must be 3 to 20 letters or digits, got {s.promo_code!r}")
        if s.promo_minimum_order_cents < 0:
            raise PolicyConfigError("promotion.minimum_order_dollars can't be negative")
        unknown = s.non_returnable_formats - KNOWN_FORMATS
        if unknown:
            raise PolicyConfigError(
                f"returns.non_returnable_formats has unknown formats {sorted(unknown)}; "
                f"allowed: {sorted(KNOWN_FORMATS)}"
            )
        for name in ("return_refund_timeline", "cancel_refund_timeline"):
            if not isinstance(getattr(s, name), str) or not getattr(s, name).strip():
                raise PolicyConfigError(f"{name} must be non-empty text")
        return s

    # Step 2. Read policy.toml as text (path.read_text), let tomllib turn that text into a dictionary
    # (tomllib.loads), then hand the dictionary to from_dict above to check it and build the settings.
    @classmethod
    def load(cls, path: Path = POLICY_PATH) -> "PolicySettings":
        return cls.from_dict(tomllib.loads(path.read_text()))

    # The same values as text, for the help pages: knowledge.py swaps {{return_window_days}} for "30".
    def template_values(self) -> dict[str, str]:
        """Values the knowledge docs can reference as {{name}}."""
        return {
            "return_window_days": str(self.return_window_days),
            "non_returnable_formats": ", ".join(sorted(self.non_returnable_formats)),
            "return_refund_timeline": self.return_refund_timeline,
            "cancel_refund_timeline": self.cancel_refund_timeline,
            "late_threshold_business_days": str(self.late_threshold_business_days),
            "promo_code": self.promo_code,
            "promo_percent_off": str(self.promo_percent_off),
            "promo_starts_on": _long_date(self.promo_starts_on),
            "promo_ends_on": _long_date(self.promo_ends_on),
            "promo_minimum_order": money(self.promo_minimum_order_cents).removesuffix(".00"),
            "promo_apply_within_days": str(self.promo_apply_within_days),
            "support_email": self.support_email,
            "follow_up_sla_business_days": str(self.follow_up_sla_business_days),
            "verify_attempts": str(self.verify_attempts),
            "postal_attempts": str(self.postal_attempts),
            "frustration_turns": str(self.frustration_turns),
        }


# Step 4. This line runs once, the moment Python first imports policy.py (when the app starts).
# SETTINGS is the one shared copy every rule reads, here and in tools.py (as policy.SETTINGS).
# Change policy.toml and start a new chat: the web app calls reload_settings (line 313), so
# the help pages and the rules both pick up the new number. No deploy.
# Loaded once at startup; a bad edit fails loudly here instead of mid-conversation.
SETTINGS = PolicySettings.load()


# Reason codes are stable strings so the procedures and tests can refer to them.
ELIGIBLE = "ELIGIBLE"
NOT_IN_ORDER = "NOT_IN_ORDER"
ORDER_CANCELLED = "ORDER_CANCELLED"
NOT_DELIVERED = "NOT_DELIVERED"
NON_RETURNABLE_FORMAT = "NON_RETURNABLE_FORMAT"
WINDOW_EXPIRED = "WINDOW_EXPIRED"
ALREADY_RETURNED = "ALREADY_RETURNED"


def _reason_text(code: str, item: dict | None) -> str:
    return {
        ELIGIBLE: "Eligible for return.",
        NOT_IN_ORDER: "This item is not part of the order.",
        ORDER_CANCELLED: "The order was cancelled, so there is nothing to return.",
        NOT_DELIVERED: "The order has not been delivered yet. Returns open once it arrives.",
        NON_RETURNABLE_FORMAT: f"{(item or {}).get('format', 'This format')} items are not returnable.".capitalize(),
        WINDOW_EXPIRED: f"The {SETTINGS.return_window_days}-day return window has closed.",
        ALREADY_RETURNED: "A return has already been started for this item.",
    }[code]


def money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def business_days_between(start: date, end: date) -> int:
    """Weekdays d with start < d <= end. Zero if end is not after start. Holidays are ignored."""
    if end <= start:
        return 0
    count = 0
    d = start + timedelta(days=1)
    while d <= end:
        if d.weekday() < 5:
            count += 1
        d += timedelta(days=1)
    return count


def line_total_cents(item: dict) -> int:
    return item["unit_price_cents"] * item["qty"]


def order_total_cents(order: dict) -> int:
    return sum(line_total_cents(i) for i in order["items"]) + order["shipping_cents"]


def return_deadline(order: dict) -> date | None:
    delivered = parse_date(order.get("delivered_at"))
    # Here's the 30 in use: the delivery date plus SETTINGS.return_window_days.
    return delivered + timedelta(days=SETTINGS.return_window_days) if delivered else None


@dataclass(frozen=True)
class ItemEligibility:
    sku: str
    title: str | None
    eligible: bool
    reason_code: str
    reason: str
    refund_cents: int

    def to_dict(self) -> dict:
        d = asdict(self)
        d["refund"] = money(d.pop("refund_cents"))
        return d


# Policy decides: return eligibility for one item, checked in a fixed order. Pure code: no API call,
# no model. tools.py check_return_eligibility calls this and saves the answer on the clipboard.
def check_item_return(order: dict, sku: str, today: date) -> ItemEligibility:
    item = next((i for i in order["items"] if i["sku"] == sku), None)

    def result(code: str) -> ItemEligibility:
        ok = code == ELIGIBLE
        return ItemEligibility(
            sku=sku,
            title=item["title"] if item else None,
            eligible=ok,
            reason_code=code,
            reason=_reason_text(code, item),
            refund_cents=line_total_cents(item) if (ok and item) else 0,
        )

    if item is None:
        return result(NOT_IN_ORDER)
    if order["status"] == "cancelled":
        return result(ORDER_CANCELLED)
    if item["format"] in SETTINGS.non_returnable_formats:
        return result(NON_RETURNABLE_FORMAT)
    if order["status"] != "delivered" or not order.get("delivered_at"):
        return result(NOT_DELIVERED)
    if item.get("return_id"):
        return result(ALREADY_RETURNED)
    if today > return_deadline(order):
        return result(WINDOW_EXPIRED)
    return result(ELIGIBLE)


def check_return_eligibility(order: dict, skus: list[str] | None, today: date) -> list[ItemEligibility]:
    """Check each requested SKU. An empty or missing list means every item in the order."""
    targets = list(dict.fromkeys(skus)) if skus else [i["sku"] for i in order["items"]]
    return [check_item_return(order, sku, today) for sku in targets]


@dataclass(frozen=True)
class CancelCheck:
    cancellable: bool
    reason: str
    refund_cents: int


# Policy decides: only orders that haven't shipped can be cancelled.
def check_cancellation(order: dict) -> CancelCheck:
    if order["status"] in CANCELLABLE_STATUSES:
        return CancelCheck(True, "Order has not shipped yet and can be cancelled.", order_total_cents(order))
    if order["status"] == "cancelled":
        return CancelCheck(False, "Order is already cancelled.", 0)
    return CancelCheck(
        False,
        f"Order status is '{order['status']}'. Only orders that have not shipped can be cancelled; "
        "once delivered, items can be returned instead.",
        0,
    )


def business_days_late(order: dict, today: date) -> int:
    """How many business days past the estimated delivery date an undelivered order is."""
    if order["status"] != "shipped" or order.get("delivered_at"):
        return 0
    estimate = parse_date(order.get("estimated_delivery"))
    return business_days_between(estimate, today) if estimate else 0


def is_significantly_late(order: dict, today: date) -> bool:
    return business_days_late(order, today) >= SETTINGS.late_threshold_business_days


# Called by the web app on every new chat (web/app.py, new_chat). It re-reads policy.toml and swaps in
# a fresh SETTINGS. If the edit is bad it raises, and the old values stay in force.
def reload_settings() -> PolicySettings:
    """Re-read policy.toml (the demo calls this on every new chat). A bad edit raises
    PolicyConfigError and the previous values stay in force."""
    global SETTINGS
    SETTINGS = PolicySettings.load()
    return SETTINGS


# --- promotions ---------------------------------------------------------------

DIGITAL_FORMATS = frozenset({"ebook", "audiobook"})  # promotions are for physical books
PROMO_OK = "ELIGIBLE"
PROMO_WRONG_CODE = "WRONG_CODE"
PROMO_ENDED = "PROMOTION_ENDED"
PROMO_PLACED_OUTSIDE = "PLACED_OUTSIDE_PROMOTION"
PROMO_TOO_LATE = "TOO_LONG_AFTER_ORDER"
PROMO_UNDER_MINIMUM = "UNDER_MINIMUM"
PROMO_ALREADY_APPLIED = "ALREADY_APPLIED"
PROMO_ORDER_CANCELLED = "ORDER_CANCELLED"


@dataclass(frozen=True)
class PromoCheck:
    eligible: bool
    reason_code: str
    reason: str
    discount_cents: int = 0
    qualifying_cents: int = 0

    def to_dict(self) -> dict:
        return {
            "eligible": self.eligible,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "discount": money(self.discount_cents),
            "qualifying_subtotal": money(self.qualifying_cents),
        }


# Policy decides: can the current promo code be added to this order after purchase? Every limit
# here comes from policy.toml.
def check_promotion(order: dict, code: str, today: date) -> PromoCheck:
    """Can this promotion be applied to this order after purchase? Pure function; values from policy.toml."""
    s = SETTINGS
    placed = parse_date(order["placed_at"])
    qualifying = sum(line_total_cents(i) for i in order["items"] if i["format"] not in DIGITAL_FORMATS and not i.get("return_id"))

    def no(code_: str, why: str) -> PromoCheck:
        return PromoCheck(False, code_, why, 0, qualifying)

    if (code or "").strip().upper() != s.promo_code:
        return no(PROMO_WRONG_CODE, "That isn't a current Bookly promotion code.")
    if today > s.promo_ends_on:
        return no(PROMO_ENDED, f"{s.promo_code} ended on {_long_date(s.promo_ends_on)}.")
    if order["status"] == "cancelled":
        return no(PROMO_ORDER_CANCELLED, "The order was cancelled.")
    if any(r.get("source") == "promotion" for r in order.get("refunds", [])):
        return no(PROMO_ALREADY_APPLIED, "A promotion has already been applied to this order.")
    if not s.promo_starts_on <= placed <= s.promo_ends_on:
        return no(PROMO_PLACED_OUTSIDE,
                  f"Only orders placed {_long_date(s.promo_starts_on)} to {_long_date(s.promo_ends_on)} qualify; "
                  f"this one was placed {_long_date(placed)}.")
    if (today - placed).days > s.promo_apply_within_days:
        return no(PROMO_TOO_LATE, f"The promotion can be added up to {s.promo_apply_within_days} days after ordering.")
    if qualifying < s.promo_minimum_order_cents:
        return no(PROMO_UNDER_MINIMUM,
                  f"Needs {money(s.promo_minimum_order_cents)} of physical books; this order has {money(qualifying)}.")
    discount = qualifying * s.promo_percent_off // 100
    return PromoCheck(True, PROMO_OK, f"{s.promo_percent_off}% off {money(qualifying)} of physical books.",
                      discount, qualifying)


def _long_date(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


# Panel: the "Rules it applied" line. agent.py attaches these to each tool call (line 766).
# Claude never reads policy.toml; it only sees each tool's answer.
def reads_for_tool(name: str) -> list[dict]:
    """policy.toml values a tool's code actually reads. The trace shows these; the model does not retrieve them."""
    s = SETTINGS
    rows: dict[str, list[tuple[str, object]]] = {
        "verify_customer": [("escalation.verify_attempts", s.verify_attempts)],
        "confirm_shipping_zip": [("escalation.postal_attempts", s.postal_attempts)],
        "get_order": [
            ("shipping.late_threshold_business_days", s.late_threshold_business_days),
            ("returns.window_days", s.return_window_days),
        ],
        "track_shipment": [("shipping.late_threshold_business_days", s.late_threshold_business_days)],
        "check_return_eligibility": [
            ("returns.window_days", s.return_window_days),
            ("returns.non_returnable_formats", ", ".join(sorted(s.non_returnable_formats)) or "none"),
            ("returns.refund_timeline", s.return_refund_timeline),
        ],
        "check_promotion": [
            ("promotion.code", s.promo_code),
            ("promotion.percent_off", s.promo_percent_off),
            ("promotion.starts_on", s.promo_starts_on.isoformat()),
            ("promotion.ends_on", s.promo_ends_on.isoformat()),
            ("promotion.minimum_order_dollars", s.promo_minimum_order_cents // 100),
            ("promotion.apply_within_days", s.promo_apply_within_days),
        ],
        "propose_action": [
            ("returns.refund_timeline", s.return_refund_timeline),
            ("cancellations.refund_timeline", s.cancel_refund_timeline),
        ],
        "confirm_action": [
            ("returns.refund_timeline", s.return_refund_timeline),
            ("cancellations.refund_timeline", s.cancel_refund_timeline),
        ],
        "get_return_status": [("returns.refund_timeline", s.return_refund_timeline)],
        "escalate_to_human": [
            ("support.follow_up_sla_business_days", s.follow_up_sla_business_days),
            ("support.email", s.support_email),
        ],
        "send_conversation_record": [("support.email", s.support_email)],
    }
    return [{"key": k, "value": v} for k, v in rows.get(name, [])]
