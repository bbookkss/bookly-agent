# Bookly's data

Bookly's backend is five separate systems, because that's how a real retailer's data looks: identity in one place, orders in another, tracking with the carriers, returns in a returns app, tickets in a helpdesk. A support agent's job is to connect them.

| System | Tables | Real-world stand-in |
|---|---|---|
| `accounts` | customers, email_history, password_resets | Identity provider |
| `orders` | orders, order_items, payments, refunds | Shopify |
| `shipping` | shipments, tracking_events, destinations | UPS / USPS / FedEx APIs |
| `returns` | returns, return_items | Returns app |
| `support` | tickets, conversations | Zendesk |

Only `accounts` stores emails. Every other system refers to a customer by `customer_id` (orders also keep `email_at_purchase`, the way Shopify does). So "where's my order?" crosses three systems: email to customer (accounts), customer to orders (orders), order to tracking (shipping).

Cross-system IDs are not foreign keys, because separate vendors can't enforce each other's IDs. `tests/test_seed_data.py` checks they line up instead.

## Files

- `bookly/data/seed.json` is the data, one section per system. Edit this one.
- `bookly/backend/local.py` loads that file and joins the systems in memory. Tests and a fresh clone don't need a database.
- `supabase/migrations/001_systems.sql` is the tables. Run it once on a new Supabase project.
- `supabase/migrations/002_promotions.sql` allows a promotion refund and enforces one promotion per order.
- `supabase/migrations/003_destinations.sql` adds `shipping.destinations`, one ZIP per order. It is not a street address. The confirm-postal endpoint answers match or not and does not return the ZIP.
- `supabase/seed.sql` is generated from seed.json (`uv run python scripts/build_seed_sql.py`). Re-run it any time to reset the demo data.

The agent's tools never read these files. They call the Bookly API (`bookly/api`), which is the only thing that talks to a backend. Old-email verification and guest orders are handled there. See [API.md](API.md).

## Customers and what each one tests

| Customer | Email | Orders | Tests |
|---|---|---|---|
| Maya Chen | maya.chen@example.com | BK-1001 in transit; BK-1002 delivered, 3 items; BK-1003 past the return window; BK-1004 processing | Every order state; the main demo |
| Jordan Patel | jordan.patel@example.com | BK-2001 ebook + hardcover; BK-2002 11 business days late | Non-returnable ebook; late order with an open ticket already on file (ESC-1042) |
| Alex Kim | alex.kim@example.com | BK-3001 | Can't see or act on someone else's order |
| Sam Rivera | sam.rivera@example.com (was samr@example.net until 2026-03-10) | BK-4001 a year ago under the old email; BK-4002 arriving tomorrow | Email changed: the old order still belongs to Sam |
| Priya Nair (personal) | priya.nair@example.com | BK-5001: hardcover already returned (RMA-5001-1), ebook not returnable | Already-returned item; nothing left to return |
| Priya Nair (work) | priya@example.org | BK-6001 processing | Two accounts, one person: the agent must not merge them |
| Lee Morgan (guest) | lee.morgan@example.com | BK-7001 | Guest checkout: an order with no account |

Typed-email cases (no extra rows): `Maya.Chen@Example.com ` matches Maya. `maya.chen@exmaple.com` matches nobody and gets the same answer as any other unknown email.

## Locked down

Row level security is on for every table, with no policies, and Supabase's browser roles (`anon`, `authenticated`) have no access to the five schemas. Nothing reaches this data except the Bookly API, which connects server-side.
