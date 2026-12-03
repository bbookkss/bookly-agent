-- Allow refunds that come from a promotion applied after purchase (e.g. WINTER15).
alter table orders.refunds drop constraint if exists refunds_source_check;
alter table orders.refunds add constraint refunds_source_check
  check (source in ('return', 'cancellation', 'goodwill', 'promotion'));

-- One promotion per order, enforced by the database too.
create unique index if not exists refunds_one_promotion_per_order
  on orders.refunds (order_id) where source = 'promotion';
