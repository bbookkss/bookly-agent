-- The ZIP on the shipping address, and nothing else.
-- Step-up verification compares what the customer types to this. The chat never receives the stored ZIP.
-- Not a full address, on purpose: a tracking number plus a carrier site is already enough to recover one.

create table if not exists shipping.destinations (
  order_id    text primary key,
  postal_code text not null check (postal_code ~ '^[0-9]{5}$')
);
