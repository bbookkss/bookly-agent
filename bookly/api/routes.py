"""One router per system. Each endpoint is a thin layer: validate input, call the backend, return JSON.

The backend is found on request.app.state, so the same routes serve the local data in tests and
Supabase in the demo.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from bookly.api import models as m
from bookly.errors import not_found

ERRORS = {404: {"model": m.ErrorResponse}, 409: {"model": m.ErrorResponse}, 422: {"model": m.ErrorResponse}}


def db(request: Request):
    return request.app.state.backend


# --- accounts ---------------------------------------------------------------

accounts = APIRouter(prefix="/accounts", tags=["accounts"], responses=ERRORS)


@accounts.get("/customers/lookup", response_model=m.CustomerMatch)
def lookup_customer(email: str, request: Request):
    """Find a customer by current or past email, ignoring case and spaces."""
    c = db(request).lookup_customer(email)
    if c is None:
        raise not_found("CUSTOMER_NOT_FOUND", "No customer with that email.")
    return c


@accounts.get("/customers/{customer_id}", response_model=m.Customer)
def get_customer(customer_id: str, request: Request):
    c = db(request).get_customer(customer_id)
    if c is None:
        raise not_found("CUSTOMER_NOT_FOUND", f"No customer {customer_id}.")
    return c


@accounts.post("/customers/{customer_id}/password-resets", response_model=m.PasswordReset, status_code=201)
def create_password_reset(customer_id: str, request: Request):
    """Send a reset link (simulated: records the request)."""
    return db(request).create_password_reset(customer_id)


# --- orders -----------------------------------------------------------------

orders = APIRouter(prefix="/orders", tags=["orders"], responses=ERRORS)


@orders.get("", response_model=m.OrderList)
def list_orders(customer_id: str, request: Request):
    """A customer's orders, newest first."""
    return {"orders": db(request).list_orders(customer_id)}


@orders.get("/{order_id}", response_model=m.Order)
def get_order(order_id: str, request: Request):
    o = db(request).get_order(order_id)
    if o is None:
        raise not_found("ORDER_NOT_FOUND", f"No order {order_id}.")
    return o


@orders.post("/{order_id}/cancel", response_model=m.CancelResult)
def cancel_order(order_id: str, body: m.CancelRequest, request: Request):
    """Cancel a processing order and refund it in full, shipping included."""
    return db(request).cancel_order(order_id, body.reason)


@orders.post("/{order_id}/promotions", response_model=m.PromotionResult, status_code=201)
def apply_promotion(order_id: str, body: m.PromotionRequest, request: Request):
    """Refund a promotion discount after purchase. One per order; never more than the books cost."""
    return db(request).apply_promotion(order_id, body.code, body.amount_cents)


# --- shipping ---------------------------------------------------------------

shipping = APIRouter(prefix="/shipping", tags=["shipping"], responses=ERRORS)


@shipping.get("/orders/{order_id}/shipment", response_model=m.Shipment)
def get_shipment(order_id: str, request: Request):
    """The shipment for an order with its tracking history, newest event first."""
    s = db(request).get_shipment(order_id)
    if s is None:
        raise not_found("SHIPMENT_NOT_FOUND", f"Order {order_id} has not shipped.")
    return s


@shipping.post("/orders/{order_id}/confirm-postal", response_model=m.PostalResult)
def confirm_postal(order_id: str, body: m.PostalConfirm, request: Request):
    """True when the ZIP matches the one on the shipment. The stored ZIP is not returned."""
    return db(request).confirm_postal(order_id, body.postal_code)


# --- returns ----------------------------------------------------------------

returns = APIRouter(prefix="/returns", tags=["returns"], responses=ERRORS)


@returns.get("", response_model=m.ReturnList)
def list_returns(order_id: str, request: Request):
    return {"returns": db(request).list_returns(order_id)}


@returns.get("/{return_id}", response_model=m.ReturnDetail)
def get_return(return_id: str, request: Request):
    """One return by RMA number, including which order it belongs to."""
    row = db(request).get_return(return_id)
    if row is None:
        raise not_found("RETURN_NOT_FOUND", f"No return {return_id}.")
    return row


@returns.post("", response_model=m.ReturnCreated, status_code=201)
def create_return(body: m.ReturnRequest, request: Request):
    """Authorize a return. Refuses items already returned or not in the order."""
    return db(request).create_return(body.order_id, body.skus, body.reason)


# --- support ----------------------------------------------------------------

support = APIRouter(prefix="/support", tags=["support"], responses=ERRORS)


@support.get("/tickets", response_model=m.TicketList)
def list_tickets(customer_id: str, request: Request):
    return {"tickets": db(request).list_tickets(customer_id)}


@support.post("/tickets", response_model=m.TicketCreated, status_code=201)
def create_ticket(body: m.TicketRequest, request: Request):
    """Hand off to a human. Adds to an open ticket on the same order instead of opening a second."""
    return db(request).create_ticket(
        body.customer_id, body.order_id, body.priority, body.subject, body.summary, body.status
    )


@support.post("/conversations", response_model=m.ConversationLogged, status_code=201)
def log_conversation(body: m.ConversationLog, request: Request):
    """Store a finished conversation for review and the containment metric."""
    return db(request).log_conversation(body.customer_id, body.outcome, body.transcript, body.trace)


ROUTERS = [accounts, orders, shipping, returns, support]
