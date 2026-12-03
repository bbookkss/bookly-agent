"""Deterministic business rules.

Anything that decides money or account outcomes lives here, not in the prompt. The model never does
date math or eligibility reasoning itself; it reads the results of these functions.

Policy *values* (return window, late threshold, refund timelines) come from bookly/policy.toml, which
the CX team owns. Policy *logic* and safe limits on those values live here, owned by engineering.
"""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

POLICY_PATH = Path(__file__).parent / "policy.toml"
KNOWN_FORMATS = frozenset({"hardcover", "paperback", "ebook", "audiobook"})
# System fact, not a CX setting: once a parcel ships, the warehouse can't pull it back.
CANCELLABLE_STATUSES = frozenset({"processing"})


class PolicyConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PolicySettings:
    return_window_days: int
    non_returnable_formats: frozenset[str]
    return_refund_timeline: str
    cancel_refund_timeline: str
    late_threshold_business_days: int

    @classmethod
    def from_dict(cls, raw: dict) -> "PolicySettings":
        """Parse and validate. CX can change values, but only within limits code considers safe."""
        try:
            s = cls(
                return_window_days=raw["returns"]["window_days"],
                non_returnable_formats=frozenset(raw["returns"]["non_returnable_formats"]),
                return_refund_timeline=raw["returns"]["refund_timeline"],
                cancel_refund_timeline=raw["cancellations"]["refund_timeline"],
                late_threshold_business_days=raw["shipping"]["late_threshold_business_days"],
            )
        except KeyError as e:
            raise PolicyConfigError(f"policy.toml is missing setting {e}") from None

        def bounded_int(name: str, value, lo: int, hi: int) -> None:
            if type(value) is not int or not lo <= value <= hi:
                raise PolicyConfigError(f"{name} must be a whole number from {lo} to {hi}, got {value!r}")

        bounded_int("returns.window_days", s.return_window_days, 0, 365)
        bounded_int("shipping.late_threshold_business_days", s.late_threshold_business_days, 1, 30)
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

    @classmethod
    def load(cls, path: Path = POLICY_PATH) -> "PolicySettings":
        return cls.from_dict(tomllib.loads(path.read_text()))

    def template_values(self) -> dict[str, str]:
        """Values the knowledge docs can reference as {{name}}."""
        return {
            "return_window_days": str(self.return_window_days),
            "non_returnable_formats": ", ".join(sorted(self.non_returnable_formats)),
            "return_refund_timeline": self.return_refund_timeline,
            "cancel_refund_timeline": self.cancel_refund_timeline,
            "late_threshold_business_days": str(self.late_threshold_business_days),
        }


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


def reload_settings() -> PolicySettings:
    """Re-read policy.toml (the demo calls this on every new chat). A bad edit raises
    PolicyConfigError and the previous values stay in force."""
    global SETTINGS
    SETTINGS = PolicySettings.load()
    return SETTINGS
