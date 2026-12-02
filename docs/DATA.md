# Bookly's data

Bookly's backend is modeled as five separate systems, because that is how a real retailer's data
looks: identity in one place, orders in another, tracking with the carriers, returns in a returns
app, tickets in a helpdesk. A support agent's job is to connect them.

| System | Tables | Real-world stand-in |
|---|---|---|
| `accounts` | customers, email_history, password_resets | Identity provider |
| `orders` | orders, order_items, payments, refunds | Shopify |
| `shipping` | shipments, tracking_events | UPS / USPS / FedEx APIs |
| `returns` | returns, return_items | Returns app |
| `support` | tickets, conversations | Zendesk |

**Only `accounts` stores emails.** Every other system refers to a customer by `customer_id`
(orders also keep `email_at_purchase`, as Shopify does). So "where's my order?" crosses three
systems: email → customer (accounts) → orders (orders) → tracking (shipping).

Cross-system IDs are not foreign keys, because separate vendors can't enforce each other's IDs.
`tests/test_seed_data.py` checks they line up instead.

## Files

- `bookly/data/seed.json`: the data, one section per system. **Edit this one.**
- `supabase/migrations/001_systems.sql`: the tables. Run once on a new Supabase project.
- `supabase/seed.sql`: generated from seed.json (`uv run python scripts/build_seed_sql.py`).
  Re-run it any time to reset the demo data.
- `bookly/store.py`: the local backend. Reads seed.json and joins the systems in memory, so the
  tests and anyone cloning the repo don't need a database.

## Customers and what each one tests

| Customer | Email | Orders | Tests |
|---|---|---|---|
| Maya Chen | maya.chen@example.com | BK-1001 in transit; BK-1002 delivered, 3 items; BK-1003 past the return window; BK-1004 processing | Every order state; the main demo |
| Jordan Patel | jordan.patel@example.com | BK-2001 ebook + hardcover; BK-2002 11 business days late | Non-returnable ebook; late order with an **open ticket already on file** (ESC-1042) |
| Alex Kim | alex.kim@example.com | BK-3001 | Can't see or act on someone else's order |
| Sam Rivera | sam.rivera@example.com (was samr@example.net until 2026-03-10) | BK-4001 a year ago under the old email; BK-4002 arriving tomorrow | Email changed: the old order still belongs to Sam |
| Priya Nair (personal) | priya.nair@example.com | BK-5001: hardcover already returned (RMA-5001-1), ebook not returnable | Already-returned item; nothing left to return |
| Priya Nair (work) | priya@example.org | BK-6001 processing | Two accounts, one person: the agent must not merge them |
| Lee Morgan (guest) | lee.morgan@example.com | BK-7001 | Guest checkout: an order with no account |

Typed-email cases (no data needed): `Maya.Chen@Example.com ` matches Maya; `maya.chen@exmaple.com`
matches nobody and gets the same answer as any other unknown email.

## Locked down

Row level security is on for every table with no policies, and Supabase's browser roles (`anon`,
`authenticated`) have no access to the five schemas. Nothing reaches this data except the Bookly
API, which connects server-side.

## Not wired up yet

The agent's tools still use the order view from `bookly/store.py`. Next step: the Bookly API
(one router per system) in front of Supabase, and tools that call it. Until then, Sam's old-email
verification and guest orders exist in the data but no tool handles them specially.
