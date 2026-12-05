"""The API contract: the shape of every request and response. FastAPI turns these into /docs."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ErrorBody(BaseModel):
    code: str = Field(examples=["ORDER_NOT_FOUND"])
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


# --- accounts ---------------------------------------------------------------


class Customer(BaseModel):
    customer_id: str = Field(examples=["CUS-001"])
    name: str
    email: str
    status: Literal["active", "closed"]
    created_at: str


class CustomerMatch(Customer):
    matched_on: Literal["current_email", "previous_email"]


class PasswordReset(BaseModel):
    reset_id: str
    expires_at: str


# --- orders -----------------------------------------------------------------


class Item(BaseModel):
    sku: str = Field(examples=["HC-SAS-02"])
    title: str
    format: Literal["hardcover", "paperback", "ebook", "audiobook"]
    qty: int
    unit_price_cents: int


class OrderSummary(BaseModel):
    order_id: str = Field(examples=["BK-1002"])
    status: Literal["processing", "shipped", "delivered", "cancelled"]
    placed_at: str
    shipping_cents: int
    items: list[Item]
    total_cents: int


class OrderList(BaseModel):
    orders: list[OrderSummary]


class Payment(BaseModel):
    method: str
    last4: str
    amount_cents: int
    status: str


class Refund(BaseModel):
    refund_id: str
    source: str
    source_id: str | None
    amount_cents: int
    status: str
    created_at: str


class Order(BaseModel):
    order_id: str
    customer_id: str | None = Field(description="null for guest checkout")
    email_at_purchase: str
    status: Literal["processing", "shipped", "delivered", "cancelled"]
    placed_at: str
    shipping_cents: int
    items: list[Item]
    payment: Payment | None
    refunds: list[Refund]


class CancelRequest(BaseModel):
    reason: str


class RefundRef(BaseModel):
    refund_id: str
    amount_cents: int
    status: str


class CancelResult(BaseModel):
    order_id: str
    status: Literal["cancelled"]
    refund: RefundRef


class PromotionRequest(BaseModel):
    code: str = Field(examples=["WINTER15"])
    amount_cents: int = Field(description="Discount to refund, computed by the caller's promotion policy")


class PromotionResult(BaseModel):
    order_id: str
    code: str
    refund: RefundRef


# --- shipping ---------------------------------------------------------------


class TrackingEvent(BaseModel):
    occurred_at: str
    code: str
    location: str
    description: str


class Shipment(BaseModel):
    shipment_id: str
    carrier: str
    tracking_number: str
    status: str
    shipped_at: str | None
    estimated_delivery: str | None
    delivered_at: str | None
    events: list[TrackingEvent] = Field(description="Newest first")


class PostalConfirm(BaseModel):
    postal_code: str = Field(examples=["80302"])


class PostalResult(BaseModel):
    match: bool


# --- returns ----------------------------------------------------------------


class ReturnItem(BaseModel):
    sku: str
    qty: int


class Return(BaseModel):
    return_id: str
    status: str
    reason: str
    created_at: str
    received_at: str | None
    items: list[ReturnItem]


class ReturnList(BaseModel):
    returns: list[Return]


class ReturnDetail(Return):
    order_id: str


class ReturnRequest(BaseModel):
    order_id: str = Field(examples=["BK-1002"])
    skus: list[str] = Field(examples=[["HC-SAS-02"]])
    reason: str


class ReturnCreated(BaseModel):
    return_id: str = Field(examples=["RMA-1002-1"])
    status: Literal["authorized"]
    refund_cents: int
    items: list[ReturnItem]


# --- support ----------------------------------------------------------------


class Ticket(BaseModel):
    ticket_id: str
    order_id: str | None
    status: str
    priority: str
    created_at: str
    subject: str
    summary: str


class TicketList(BaseModel):
    tickets: list[Ticket]


class TicketRequest(BaseModel):
    customer_id: str | None = None
    order_id: str | None = None
    priority: Literal["low", "normal", "high"] = "normal"
    subject: str
    summary: str
    # A conversation record with no open issue is stored closed, so it doesn't look like a missed follow-up.
    status: Literal["open", "closed"] = "open"


class TicketCreated(BaseModel):
    ticket_id: str
    status: str
    existing: bool = Field(description="True when an open ticket on the same order was updated instead")


class ConversationLog(BaseModel):
    customer_id: str | None = None
    outcome: Literal["contained", "handed_off", "unresolved"] | None = None
    transcript: list = []
    trace: list = []


class ConversationLogged(BaseModel):
    conversation_id: str
