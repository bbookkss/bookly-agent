-- GENERATED from bookly/data/seed.json by scripts/build_seed_sql.py. Do not edit by hand.
-- Resets every Bookly system to the demo data. Safe to re-run.

begin;

truncate accounts.customers, accounts.email_history, accounts.password_resets, orders.orders, orders.order_items, orders.payments, orders.refunds, shipping.shipments, shipping.destinations, shipping.tracking_events, returns.returns, returns.return_items, support.tickets, support.conversations restart identity cascade;

insert into accounts.customers (customer_id, name, email, status, created_at) values
  ('CUS-001', 'Maya Chen', 'maya.chen@example.com', 'active', '2024-02-11'),
  ('CUS-002', 'Jordan Patel', 'jordan.patel@example.com', 'active', '2025-06-30'),
  ('CUS-003', 'Alex Kim', 'alex.kim@example.com', 'active', '2025-09-03'),
  ('CUS-004', 'Sam Rivera', 'sam.rivera@example.com', 'active', '2024-05-02'),
  ('CUS-005', 'Priya Nair', 'priya.nair@example.com', 'active', '2025-01-15'),
  ('CUS-006', 'Priya Nair', 'priya@example.org', 'active', '2026-04-08');

insert into accounts.email_history (customer_id, email, valid_from, valid_to) values
  ('CUS-004', 'samr@example.net', '2024-05-02', '2026-03-10'),
  ('CUS-004', 'sam.rivera@example.com', '2026-03-10', null);

insert into orders.orders (order_id, customer_id, email_at_purchase, status, placed_at, shipping_cents) values
  ('BK-1001', 'CUS-001', 'maya.chen@example.com', 'shipped', '2026-11-26', 499),
  ('BK-1002', 'CUS-001', 'maya.chen@example.com', 'delivered', '2026-11-14', 0),
  ('BK-1003', 'CUS-001', 'maya.chen@example.com', 'delivered', '2026-10-14', 499),
  ('BK-1004', 'CUS-001', 'maya.chen@example.com', 'processing', '2026-12-01', 0),
  ('BK-2001', 'CUS-002', 'jordan.patel@example.com', 'delivered', '2026-11-21', 0),
  ('BK-2002', 'CUS-002', 'jordan.patel@example.com', 'shipped', '2026-11-09', 499),
  ('BK-3001', 'CUS-003', 'alex.kim@example.com', 'delivered', '2026-11-24', 0),
  ('BK-4001', 'CUS-004', 'samr@example.net', 'delivered', '2025-12-08', 499),
  ('BK-4002', 'CUS-004', 'sam.rivera@example.com', 'shipped', '2026-11-27', 499),
  ('BK-5001', 'CUS-005', 'priya.nair@example.com', 'delivered', '2026-11-14', 499),
  ('BK-6001', 'CUS-006', 'priya@example.org', 'processing', '2026-12-02', 0),
  ('BK-7001', null, 'lee.morgan@example.com', 'delivered', '2026-11-19', 499);

insert into orders.order_items (order_id, sku, title, format, qty, unit_price_cents) values
  ('BK-1001', 'HC-LKA-01', 'The Lighthouse Keeper''s Atlas', 'hardcover', 1, 2700),
  ('BK-1002', 'HC-SAS-02', 'Salt and Signal', 'hardcover', 1, 2800),
  ('BK-1002', 'PB-FGQ-03', 'A Field Guide to Quiet Places', 'paperback', 1, 1800),
  ('BK-1002', 'HC-CDA-04', 'The Cartographer''s Daughter', 'hardcover', 1, 3200),
  ('BK-1003', 'PB-WTR-05', 'Winter Tides', 'paperback', 1, 1600),
  ('BK-1004', 'HC-GLS-06', 'Glass Orchard', 'hardcover', 1, 3000),
  ('BK-1004', 'PB-MNR-07', 'Small Hours at the Mill', 'paperback', 1, 1500),
  ('BK-2001', 'EB-NLW-08', 'Northern Lights Over Water', 'ebook', 1, 1299),
  ('BK-2001', 'HC-ORL-09', 'The Orchard Ledger', 'hardcover', 1, 2600),
  ('BK-2002', 'PB-RVR-10', 'River Without a Map', 'paperback', 1, 1900),
  ('BK-3001', 'HC-BEE-11', 'Bees of the Long Valley', 'hardcover', 1, 3400),
  ('BK-3001', 'PB-FOX-12', 'The Fox at Fenwick Lane', 'paperback', 1, 1400),
  ('BK-4001', 'PB-OWL-13', 'Owls of the Upper Meadow', 'paperback', 1, 1700),
  ('BK-4002', 'HC-TDB-14', 'Tide Tables for Beginners', 'hardcover', 1, 2900),
  ('BK-5001', 'HC-WLD-15', 'The Willow Door', 'hardcover', 1, 2500),
  ('BK-5001', 'EB-SPR-16', 'Spring Comes Twice', 'ebook', 1, 999),
  ('BK-6001', 'HC-DQR-17', 'Designing Quiet Rooms', 'hardcover', 1, 4200),
  ('BK-7001', 'PB-LMS-18', 'Lemon Season', 'paperback', 1, 1500);

insert into orders.payments (payment_id, order_id, method, last4, amount_cents, status, created_at) values
  ('PAY-1001', 'BK-1001', 'visa', '4242', 3199, 'captured', '2026-11-26'),
  ('PAY-1002', 'BK-1002', 'visa', '4242', 7800, 'captured', '2026-11-14'),
  ('PAY-1003', 'BK-1003', 'visa', '4242', 2099, 'captured', '2026-10-14'),
  ('PAY-1004', 'BK-1004', 'visa', '4242', 4500, 'authorized', '2026-12-01'),
  ('PAY-2001', 'BK-2001', 'mastercard', '5454', 3899, 'captured', '2026-11-21'),
  ('PAY-2002', 'BK-2002', 'mastercard', '5454', 2399, 'captured', '2026-11-09'),
  ('PAY-3001', 'BK-3001', 'amex', '0005', 4800, 'captured', '2026-11-24'),
  ('PAY-4001', 'BK-4001', 'visa', '1881', 2199, 'captured', '2025-12-08'),
  ('PAY-4002', 'BK-4002', 'visa', '1881', 3399, 'captured', '2026-11-27'),
  ('PAY-5001', 'BK-5001', 'visa', '7310', 3998, 'captured', '2026-11-14'),
  ('PAY-6001', 'BK-6001', 'amex', '3007', 4200, 'authorized', '2026-12-02'),
  ('PAY-7001', 'BK-7001', 'discover', '1117', 1999, 'captured', '2026-11-19');

insert into orders.refunds (refund_id, order_id, source, source_id, amount_cents, status, created_at) values
  ('REF-5001-1', 'BK-5001', 'return', 'RMA-5001-1', 2500, 'issued', '2026-11-28');

insert into shipping.shipments (shipment_id, order_id, carrier, tracking_number, status, shipped_at, estimated_delivery, delivered_at) values
  ('SHP-1001', 'BK-1001', 'UPS', '1Z84X2W70391025566', 'in_transit', '2026-11-28', '2026-12-04', null),
  ('SHP-1002', 'BK-1002', 'UPS', '1Z84X2W70391019823', 'delivered', '2026-11-16', '2026-11-20', '2026-11-20'),
  ('SHP-1003', 'BK-1003', 'USPS', '9400111899223344556677', 'delivered', '2026-10-16', '2026-10-20', '2026-10-20'),
  ('SHP-2001', 'BK-2001', 'FedEx', '784512369014', 'delivered', '2026-11-22', '2026-11-25', '2026-11-25'),
  ('SHP-2002', 'BK-2002', 'USPS', '9400111899228877665544', 'in_transit', '2026-11-11', '2026-11-17', null),
  ('SHP-3001', 'BK-3001', 'UPS', '1Z84X2W70391033341', 'delivered', '2026-11-25', '2026-11-30', '2026-11-30'),
  ('SHP-4001', 'BK-4001', 'USPS', '9400111899221122334455', 'delivered', '2025-12-09', '2025-12-12', '2025-12-12'),
  ('SHP-4002', 'BK-4002', 'UPS', '1Z84X2W70391040012', 'in_transit', '2026-11-30', '2026-12-03', null),
  ('SHP-5001', 'BK-5001', 'UPS', '1Z84X2W70391051177', 'delivered', '2026-11-16', '2026-11-18', '2026-11-18'),
  ('SHP-7001', 'BK-7001', 'FedEx', '784512369771', 'delivered', '2026-11-20', '2026-11-24', '2026-11-24');

insert into shipping.destinations (order_id, postal_code) values
  ('BK-1001', '80302'),
  ('BK-1002', '80302'),
  ('BK-1003', '80302'),
  ('BK-1004', '80302'),
  ('BK-2001', '78701'),
  ('BK-2002', '78701'),
  ('BK-3001', '98101'),
  ('BK-4001', '97205'),
  ('BK-4002', '97205'),
  ('BK-5001', '60614'),
  ('BK-6001', '60601'),
  ('BK-7001', '80205');

insert into shipping.tracking_events (shipment_id, occurred_at, code, location, description) values
  ('SHP-1001', '2026-11-28T16:05:00Z', 'picked_up', 'Columbus, OH', 'Picked up by UPS'),
  ('SHP-1001', '2026-11-30T09:40:00Z', 'in_transit', 'Louisville, KY', 'Departed UPS facility'),
  ('SHP-1001', '2026-12-01T22:15:00Z', 'in_transit', 'Denver, CO', 'Arrived at UPS facility'),
  ('SHP-1002', '2026-11-16T15:20:00Z', 'picked_up', 'Columbus, OH', 'Picked up by UPS'),
  ('SHP-1002', '2026-11-18T11:02:00Z', 'in_transit', 'Louisville, KY', 'Departed UPS facility'),
  ('SHP-1002', '2026-11-20T08:30:00Z', 'out_for_delivery', 'Boulder, CO', 'Out for delivery'),
  ('SHP-1002', '2026-11-20T17:48:00Z', 'delivered', 'Boulder, CO', 'Delivered, left at front door'),
  ('SHP-1003', '2026-10-16T14:00:00Z', 'picked_up', 'Columbus, OH', 'Accepted at USPS origin facility'),
  ('SHP-1003', '2026-10-20T15:12:00Z', 'delivered', 'Boulder, CO', 'Delivered, in mailbox'),
  ('SHP-2001', '2026-11-22T13:30:00Z', 'picked_up', 'Columbus, OH', 'Picked up by FedEx'),
  ('SHP-2001', '2026-11-25T19:05:00Z', 'delivered', 'Austin, TX', 'Delivered, signed for by J. PATEL'),
  ('SHP-2002', '2026-11-11T14:45:00Z', 'picked_up', 'Columbus, OH', 'Accepted at USPS origin facility'),
  ('SHP-2002', '2026-11-12T23:10:00Z', 'in_transit', 'Indianapolis, IN', 'Arrived at USPS regional facility'),
  ('SHP-2002', '2026-11-14T06:25:00Z', 'in_transit', 'Memphis, TN', 'Departed USPS regional facility'),
  ('SHP-3001', '2026-11-25T16:40:00Z', 'picked_up', 'Columbus, OH', 'Picked up by UPS'),
  ('SHP-3001', '2026-11-30T18:22:00Z', 'delivered', 'Seattle, WA', 'Delivered, handed to resident'),
  ('SHP-4001', '2025-12-09T14:10:00Z', 'picked_up', 'Columbus, OH', 'Accepted at USPS origin facility'),
  ('SHP-4001', '2025-12-12T16:55:00Z', 'delivered', 'Portland, OR', 'Delivered, in mailbox'),
  ('SHP-4002', '2026-11-30T15:35:00Z', 'picked_up', 'Columbus, OH', 'Picked up by UPS'),
  ('SHP-4002', '2026-12-02T04:50:00Z', 'in_transit', 'Sacramento, CA', 'Arrived at UPS facility'),
  ('SHP-5001', '2026-11-16T15:00:00Z', 'picked_up', 'Columbus, OH', 'Picked up by UPS'),
  ('SHP-5001', '2026-11-18T17:30:00Z', 'delivered', 'Chicago, IL', 'Delivered, left with building front desk'),
  ('SHP-7001', '2026-11-20T13:15:00Z', 'picked_up', 'Columbus, OH', 'Picked up by FedEx'),
  ('SHP-7001', '2026-11-24T20:02:00Z', 'delivered', 'Denver, CO', 'Delivered, left at front door');

insert into returns.returns (return_id, order_id, customer_id, status, reason, created_at, received_at) values
  ('RMA-5001-1', 'BK-5001', 'CUS-005', 'refunded', 'Gift duplicate', '2026-11-21', '2026-11-26');

insert into returns.return_items (return_id, order_id, sku, qty) values
  ('RMA-5001-1', 'BK-5001', 'HC-WLD-15', 1);

insert into support.tickets (ticket_id, customer_id, order_id, channel, status, priority, created_at, subject, summary) values
  ('ESC-1042', 'CUS-002', 'BK-2002', 'email', 'open', 'normal', '2026-11-24', 'My order still hasn''t arrived', 'Customer reported BK-2002 not delivered. Agent asked them to wait 3 more business days for USPS. No follow-up since.'),
  ('ESC-0987', 'CUS-001', 'BK-1003', 'chat', 'closed', 'low', '2026-10-22', 'Gift note missing', 'Customer asked why the gift note was not included in BK-1003. Apologized and noted the feedback. Resolved.');

commit;
