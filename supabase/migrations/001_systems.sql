-- Bookly's backend, modeled as five separate systems.
--
-- In a real company these would be five vendors (an identity provider, Shopify, the carriers,
-- a returns app, Zendesk). Here each is its own Postgres schema. Systems refer to customers by
-- customer_id; only `accounts` stores emails. The Bookly API (bookly/api) is the only thing that
-- connects to this database, and each of its routers reads only its own schema.
--
-- Cross-system references (e.g. shipping.shipments.order_id) are deliberately NOT foreign keys:
-- separate vendors can't enforce each other's IDs. The seed test checks they line up instead.
--
-- Run once on a fresh Supabase project, then run supabase/seed.sql (which can be re-run any time
-- to reset the demo data).

-- ---------------------------------------------------------------------------
-- accounts: who the customer is (stand-in for an identity provider)
-- ---------------------------------------------------------------------------
create schema if not exists accounts;

create table accounts.customers (
  customer_id text primary key,
  name        text not null,
  email       text not null check (email = lower(trim(email))),
  status      text not null default 'active' check (status in ('active', 'closed')),
  created_at  date not null
);
create unique index customers_email_key on accounts.customers (email);

-- Every email a customer has used, so an order placed under an old address still verifies.
create table accounts.email_history (
  customer_id text not null references accounts.customers,
  email       text not null check (email = lower(trim(email))),
  valid_from  date not null,
  valid_to    date,
  primary key (customer_id, email)
);
create index email_history_email_idx on accounts.email_history (email);

create table accounts.password_resets (
  reset_id     text primary key,
  customer_id  text not null references accounts.customers,
  requested_at timestamptz not null default now(),
  expires_at   timestamptz not null,
  used_at      timestamptz
);

-- ---------------------------------------------------------------------------
-- orders: what was bought and paid for (stand-in for Shopify)
-- ---------------------------------------------------------------------------
create schema if not exists orders;

create table orders.orders (
  order_id          text primary key,
  customer_id       text,              -- null for guest checkout
  email_at_purchase text not null check (email_at_purchase = lower(trim(email_at_purchase))),
  status            text not null check (status in ('processing', 'shipped', 'delivered', 'cancelled')),
  placed_at         date not null,
  shipping_cents    integer not null check (shipping_cents >= 0)
);
create index orders_customer_idx on orders.orders (customer_id);

create table orders.order_items (
  order_id         text not null references orders.orders on delete cascade,
  sku              text not null,
  title            text not null,
  format           text not null check (format in ('hardcover', 'paperback', 'ebook', 'audiobook')),
  qty              integer not null check (qty > 0),
  unit_price_cents integer not null check (unit_price_cents >= 0),
  primary key (order_id, sku)
);

create table orders.payments (
  payment_id   text primary key,
  order_id     text not null references orders.orders on delete cascade,
  method       text not null,
  last4        text not null check (last4 ~ '^[0-9]{4}$'),
  amount_cents integer not null check (amount_cents >= 0),
  status       text not null check (status in ('authorized', 'captured', 'voided')),
  created_at   date not null
);

create table orders.refunds (
  refund_id    text primary key,
  order_id     text not null references orders.orders on delete cascade,
  source       text not null check (source in ('return', 'cancellation', 'goodwill', 'promotion')),
  source_id    text,                   -- the return or ticket that caused it
  amount_cents integer not null check (amount_cents > 0),
  status       text not null check (status in ('pending', 'issued')),
  created_at   date not null
);

-- ---------------------------------------------------------------------------
-- shipping: where the package is (stand-in for carrier APIs)
-- ---------------------------------------------------------------------------
create schema if not exists shipping;

create table shipping.shipments (
  shipment_id        text primary key,
  order_id           text not null,
  carrier            text not null,
  tracking_number    text not null unique,
  status             text not null check (status in ('label_created', 'in_transit', 'delivered', 'exception')),
  shipped_at         date,
  estimated_delivery date,
  delivered_at       date
);
create index shipments_order_idx on shipping.shipments (order_id);

create table shipping.tracking_events (
  event_id    bigint generated always as identity primary key,
  shipment_id text not null references shipping.shipments on delete cascade,
  occurred_at timestamptz not null,
  code        text not null check (code in ('picked_up', 'in_transit', 'out_for_delivery', 'delivered', 'exception')),
  location    text not null,
  description text not null
);
create index tracking_events_shipment_idx on shipping.tracking_events (shipment_id, occurred_at);

-- ---------------------------------------------------------------------------
-- returns: return authorizations (stand-in for a returns app)
-- ---------------------------------------------------------------------------
create schema if not exists returns;

create table returns.returns (
  return_id   text primary key,
  order_id    text not null,
  customer_id text not null,
  status      text not null check (status in ('authorized', 'received', 'refunded')),
  reason      text not null,
  created_at  date not null,
  received_at date
);
create index returns_order_idx on returns.returns (order_id);

create table returns.return_items (
  return_id text not null references returns.returns on delete cascade,
  order_id  text not null,
  sku       text not null,
  qty       integer not null check (qty > 0),
  primary key (return_id, sku)
);
-- An item can only be returned once.
create unique index return_items_once on returns.return_items (order_id, sku);

-- ---------------------------------------------------------------------------
-- support: tickets and agent conversation logs (stand-in for Zendesk)
-- ---------------------------------------------------------------------------
create schema if not exists support;

create table support.tickets (
  ticket_id   text primary key,
  customer_id text,                    -- null when the customer couldn't be verified
  order_id    text,
  channel     text not null check (channel in ('email', 'chat', 'phone', 'agent_handoff')),
  status      text not null check (status in ('open', 'pending', 'closed')),
  priority    text not null check (priority in ('low', 'normal', 'high')),
  created_at  date not null,
  subject     text not null,
  summary     text not null
);
create index tickets_customer_idx on support.tickets (customer_id);

create table support.conversations (
  conversation_id text primary key,
  customer_id     text,
  started_at      timestamptz not null default now(),
  ended_at        timestamptz,
  outcome         text check (outcome in ('contained', 'handed_off', 'unresolved')),
  transcript      jsonb not null default '[]',
  trace           jsonb not null default '[]'
);

-- ---------------------------------------------------------------------------
-- Lock it down. Row level security on with no policies, and no access for Supabase's public
-- roles: nothing reaches this data through the browser or the auto-generated REST API. Only the
-- Bookly API, connecting as the database owner, can read or write.
-- ---------------------------------------------------------------------------
do $$
declare t record;
begin
  for t in
    select schemaname, tablename from pg_tables
    where schemaname in ('accounts', 'orders', 'shipping', 'returns', 'support')
  loop
    execute format('alter table %I.%I enable row level security', t.schemaname, t.tablename);
  end loop;
end $$;

revoke all on schema accounts, orders, shipping, returns, support from anon, authenticated;
