"""Per-conversation state held in code, not in the model's context.

The model can read parts of this through tool results, but only code writes it. Guardrails in
bookly/tools.py check this object, which is why they can't be talked around.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

# Security: an offer (return, cancel or promo) waiting for the customer's yes. propose_action writes
# it. confirm_action carries it out only if it was made on an earlier message and the live data still
# matches. One live offer at a time.
@dataclass
class Proposal:
    proposal_id: str
    action: str  # "return" | "cancel" | "apply_promotion"
    order_id: str
    skus: list[str]
    reason: str
    summary: str
    refund_cents: int
    created_turn: int
    status: str = "pending"  # pending | confirmed | superseded | expired
    promo_code: str | None = None


# The clipboard. One per chat, made with the agent (agent.py line 145) and handed to
# every tool as ctx.state. Only code writes it. Claude only sees what tool results show it.
@dataclass
class ConversationState:
    # Turns: bumped once per customer message by begin_turn (called at agent.py line 242).
    turn: int = 0
    # Identity: written only by verify_customer, once the email and order number match. Every tool
    # that touches an order checks these first (tools.py _owned_order).
    verified_email: str | None = None  # the email the customer verified with (may be a past one)
    customer_first_name: str | None = None
    verified_customer_id: str | None = None  # set by verify_customer; None for a guest
    verified_guest_order: str | None = None  # guest checkout: the one order they proved
    # Identity: wrong guesses so far. At the limit in policy.toml, lookups stop and a person is offered.
    failed_verifications: int = 0
    selected_order_id: str | None = None
    # Leftovers from the removed ZIP check (postal_*, zip_challenge). No live tool sets these.
    # Order ids whose shipping ZIP the customer confirmed in this chat.
    postal_verified: list[str] = field(default_factory=list)
    failed_postal: int = 0
    postal_locked: bool = False
    # Set while a tool is hiding a tracking number. The widget shows a ZIP box for this order.
    zip_challenge: str | None = None
    # Handoff: open_tickets through pending_rules feed the five rules in escalation.py.
    # Open tickets from the last successful verify. Code reads these for escalation rules.
    open_tickets: list[dict] = field(default_factory=list)
    frustration_score: int = 0
    # order_id -> status, from lookups in this chat. Code reads it for the delivered-but-missing rule.
    order_status: dict[str, str] = field(default_factory=dict)
    # Turn in which the customer last said an order never arrived.
    not_received_turn: int | None = None
    fired_rules: list[dict] = field(default_factory=list)
    pending_rules: list[dict] = field(default_factory=list)
    # Handoff: once this is set, agent.py limits Claude (waiting) or keeps it out entirely (active).
    # Live handoff. status is "waiting" until a person joins, then "active".
    handoff: dict | None = None
    # Policy decides: saved eligibility checks. propose_action won't offer a return without one.
    # order_id -> sku -> eligibility result dict (as returned to the model)
    eligibility: dict[str, dict[str, dict]] = field(default_factory=dict)
    # order_id -> promotion check result (as returned to the model), plus the code checked
    promo_checks: dict[str, dict] = field(default_factory=dict)
    # Security: offers waiting for a yes, and what was actually done. Only code moves an offer along.
    proposals: dict[str, Proposal] = field(default_factory=dict)
    completed_actions: list[dict] = field(default_factory=list)
    escalations: list[dict] = field(default_factory=list)
    # Privacy: emails are simulated and land here. They only ever go to the email on the account.
    # Mock outbound email. Only a real account receives a reset link; the model is never told which.
    outbox: list[dict] = field(default_factory=list)
    _counters: dict[str, int] = field(default_factory=dict)

    def begin_turn(self) -> int:
        """Called once per customer message, before the model runs."""
        self.turn += 1
        return self.turn

    @property
    def is_verified(self) -> bool:
        return self.verified_email is not None

    @property
    def verification_locked(self) -> bool:
        from bookly import policy

        return not self.is_verified and self.failed_verifications >= policy.SETTINGS.verify_attempts

    # Handoff: true once a teammate has joined. agent.py then never calls Claude (line 255).
    @property
    def human_has_chat(self) -> bool:
        return bool(self.handoff and self.handoff.get("status") == "active")

    @property
    def bot_paused(self) -> bool:
        """Once a person has joined, the model stays quiet. While the handoff is only waiting, a limited turn still runs."""
        return self.human_has_chat

    def next_id(self, prefix: str) -> str:
        n = self._counters.get(prefix, 0) + 1
        self._counters[prefix] = n
        return f"{prefix}-{n}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("_counters")
        return d
