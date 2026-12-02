# Check an order's status

1. Ask for the email on the account and the order number, if you don't have them yet.
2. Confirm their identity with verify_customer.
3. Look up the order with get_order.
4. Tell them the status in one or two sentences, using the dates from the order:
   - Processing: it hasn't shipped yet, and it can still be cancelled.
   - Shipped: give the carrier, tracking number and estimated delivery date.
   - Delivered: give the delivery date. If they say it never arrived, hand off to a person.
5. If the order shows as significantly late, apologize, explain that the support team will open a trace with the carrier, and hand off to a person with escalate_to_human.
