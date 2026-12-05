# Bookly API

The Bookly API stands in for Bookly's real systems. Five routers, one per system, each reading
only its own schema. The agent never sees this API directly. Its tools call it.

## Conventions

- JSON in, JSON out. Money is integer cents (`amount_cents`); the tools format it for the customer.
- Dates are `YYYY-MM-DD`; timestamps are ISO 8601 UTC.
- Every request needs the header `X-Bookly-Key` (one shared service key, server-to-server). The
  browser never calls this API.
- Errors always look the same:
  ```json
  { "error": { "code": "ORDER_NOT_FOUND", "message": "No order BK-9999." } }
  ```
- Interactive docs are generated at `/docs` (FastAPI does this from the code).

## Who enforces what

| Rule | Where | Why |
|---|---|---|
| An item can only be returned once; only processing orders can be cancelled | API (and the database) | These are facts about the data. Any app at Bookly has to respect them, not just the agent. |
| 30-day window, ebooks not returnable, "late" threshold | Agent's policy layer (`policy.py`) | Support policy the CX team tunes. A real returns app might own the window too. I kept it here so they can change the number without an engineer. |
| Is this person who they say they are; did they confirm | Agent's tools | Only the conversation knows this. |

---

## accounts

### `GET /accounts/customers/lookup?email={email}`
Find a customer by email. Matches current **or past** emails, ignoring case and spaces.
```json
200 { "customer_id": "CUS-004", "name": "Sam Rivera", "email": "sam.rivera@example.com",
      "status": "active", "matched_on": "previous_email" }
404 CUSTOMER_NOT_FOUND
```
`matched_on` is `current_email` or `previous_email`. That lets the agent tell Sam their
email was updated (masked) instead of silently using the old one.

### `GET /accounts/customers/{customer_id}`
```json
200 { "customer_id": "CUS-001", "name": "Ben Bookstaver", "email": "ben.bookstaver@example.com",
      "status": "active", "created_at": "2024-02-11" }
404 CUSTOMER_NOT_FOUND
```

### `POST /accounts/customers/{customer_id}/password-resets`
Sends a reset link (simulated: records a row).
```json
201 { "reset_id": "RST-1", "expires_at": "2026-12-02T15:00:00Z" }
404 CUSTOMER_NOT_FOUND
```
The API is honest about whether the customer exists; the **tool** hides it from the chat (same
reply either way). The API is for trusted callers; the chat is not.

---

## orders

### `GET /orders?customer_id={id}`
A customer's orders, newest first. Summary only.
```json
200 { "orders": [ { "order_id": "BK-1004", "status": "processing", "placed_at": "2026-12-01",
                    "item_count": 2, "total_cents": 4500 } ] }
```

### `GET /orders/{order_id}`
```json
200 { "order_id": "BK-1002", "customer_id": "CUS-001", "email_at_purchase": "ben.bookstaver@example.com",
      "status": "delivered", "placed_at": "2026-11-14", "shipping_cents": 0,
      "items": [ { "sku": "HC-SAS-02", "title": "Salt and Signal", "format": "hardcover",
                   "qty": 1, "unit_price_cents": 2800 } ],
      "payment": { "method": "visa", "last4": "4242", "amount_cents": 7800, "status": "captured" },
      "refunds": [] }
404 ORDER_NOT_FOUND
```
Guest orders have `"customer_id": null`.

### `POST /orders/{order_id}/cancel`
```json
body { "reason": "Ordered by mistake" }
200 { "order_id": "BK-1004", "status": "cancelled",
      "refund": { "refund_id": "REF-1004-1", "amount_cents": 4500, "status": "pending" } }
404 ORDER_NOT_FOUND
409 NOT_CANCELLABLE        (already shipped, delivered or cancelled)
```

### `POST /orders/{order_id}/promotions`
Refund a promotion discount after purchase (e.g. a customer forgot WINTER15 at checkout).
```json
body { "code": "WINTER15", "amount_cents": 675 }
201 { "order_id": "BK-1004", "code": "WINTER15",
      "refund": { "refund_id": "REF-1004-1", "amount_cents": 675, "status": "pending" } }
409 PROMO_ALREADY_APPLIED | ORDER_CANCELLED
422 INVALID_AMOUNT          (more than the books cost)
```
The API only guards the data (once per order, never more than the subtotal). Whether the code
applies (dates, minimum, how many days after ordering) is the agent's policy layer, set in policy.toml.

---

## shipping

### `GET /shipping/orders/{order_id}/shipment`
The shipment for an order, with its tracking history.
```json
200 { "shipment_id": "SHP-2002", "carrier": "USPS", "tracking_number": "9400111899228877665544",
      "status": "in_transit", "shipped_at": "2026-11-11", "estimated_delivery": "2026-11-17",
      "delivered_at": null,
      "events": [ { "occurred_at": "2026-11-14T06:25:00Z", "code": "in_transit",
                    "location": "Memphis, TN", "description": "Departed USPS regional facility" } ] }
404 SHIPMENT_NOT_FOUND     (order hasn't shipped yet)
```
Events are newest first, so "where is it right now" is `events[0]`. The API returns the tracking number and the locations. The tool strips both until the customer confirms the ZIP.

### `POST /shipping/orders/{order_id}/confirm-postal`
```json
body { "postal_code": "80302" }
200 { "match": true }
404 DESTINATION_NOT_FOUND
```
A wrong ZIP is `match: false`, not a 404. The stored ZIP is never in the response.

---

## returns

### `GET /returns?order_id={id}`
```json
200 { "returns": [ { "return_id": "RMA-5001-1", "status": "refunded", "created_at": "2026-11-21",
                     "items": [ { "sku": "HC-WLD-15", "qty": 1 } ] } ] }
```

### `GET /returns/{return_id}`
One return, including which order it belongs to. The tool treats a missing return and someone else's return the same.
```json
200 { "return_id": "RMA-5001-1", "order_id": "BK-5001", "status": "refunded",
      "reason": "Gift duplicate", "created_at": "2026-11-21", "received_at": "2026-11-26",
      "items": [ { "sku": "HC-WLD-15", "qty": 1 } ] }
404 RETURN_NOT_FOUND
```

### `POST /returns`
```json
body { "order_id": "BK-1002", "skus": ["HC-SAS-02"], "reason": "Duplicate gift" }
201 { "return_id": "RMA-1002-1", "status": "authorized", "refund_cents": 2800,
      "items": [ { "sku": "HC-SAS-02", "qty": 1 } ] }
404 ORDER_NOT_FOUND
409 ITEM_ALREADY_RETURNED | ORDER_NOT_DELIVERED
422 SKU_NOT_IN_ORDER
```
The return ID comes from the database now, not the conversation, so two chats can't create the
same RMA number.

---

## support

### `GET /support/tickets?customer_id={id}`
```json
200 { "tickets": [ { "ticket_id": "ESC-1042", "order_id": "BK-2002", "status": "open",
                     "created_at": "2026-11-24", "subject": "My order still hasn't arrived",
                     "summary": "..." } ] }
```

### `POST /support/tickets`
Hand-off to a human. If that customer already has an open ticket on the same order, the summary
is appended to it and the same ticket id comes back. A `high` priority on the new note raises
the ticket to high. It never lowers one.
```json
body { "customer_id": "CUS-002", "order_id": "BK-2002", "priority": "high",
       "subject": "Late shipment", "summary": "What the customer needs and what was done." }
201 { "ticket_id": "ESC-1043", "status": "open", "existing": false }
```
`existing` is true when it updated the open ticket instead of creating one. The status code is
still 201.

### `POST /support/conversations`
Log a finished conversation (transcript, trace, outcome) for review and the containment metric.
```json
body { "customer_id": "CUS-001", "outcome": "contained", "transcript": [...], "trace": [...] }
201 { "conversation_id": "CNV-1" }
```

---

## Tools → endpoints

What Claude sees is narrower than the API. No tool takes a `customer_id`; the tool fills it in
from the verified customer.

| Tool (what Claude calls) | Endpoints it uses |
|---|---|
| `verify_customer(email, order_id)` | `GET /accounts/customers/lookup`, `GET /orders/{id}` (does the order belong to them?) |
| `list_orders()` | `GET /orders?customer_id=` |
| `get_order(order_id)` | `GET /orders/{id}`, `GET /shipping/orders/{id}/shipment`, `GET /returns?order_id=` |
| `track_shipment(order_id)` **new** | `GET /shipping/orders/{id}/shipment` |
| `check_return_eligibility(order_id, skus)` | `GET /orders/{id}`, shipment, returns, then `policy.py` |
| `check_promotion(order_id, code)` | `GET /orders/{id}` (with refunds), then `policy.py` |
| `propose_action(...)` | none (writes nothing; the proposal lives in the conversation) |
| `confirm_action(proposal_id)` | `POST /returns`, `POST /orders/{id}/cancel`, or `POST /orders/{id}/promotions` |
| `send_password_reset(email)` | `GET /accounts/customers/lookup`, `POST .../password-resets` |
| `confirm_shipping_zip(order_id, postal_code)` | `POST /shipping/orders/{id}/confirm-postal` |
| `get_return_status(return_id)` | `GET /returns/{return_id}`, then the order, to confirm it's theirs |
| `send_conversation_record(summary)` | the customer's current email, then `POST /support/tickets` (no email argument) |
| `escalate_to_human(reason, summary)` | `POST /support/tickets` |
| *(start of a verified conversation)* | `GET /support/tickets?customer_id=`, so the agent knows about ESC-1042 before Bob explains |
