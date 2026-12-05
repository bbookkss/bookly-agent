# Check an order's status

1. Ask for the email on the account and the order number, if you don't have them yet.
2. Confirm their identity with verify_customer.
3. Look up the order with get_order.
4. Tell them the status in one or two sentences, using the dates from the order. Give the status, the carrier, and the dates right away.
   - Processing: it hasn't shipped yet, and it can still be cancelled.
   - Shipped: give the carrier and the estimated delivery date.
   - Delivered: give the delivery date. If they say it never arrived, hand off to a person.
5. A tracking number and scan locations (cities) stay hidden until the customer confirms the shipping ZIP. If the tool says tracking is withheld, ask them to type the ZIP from their confirmation email. A ZIP box is on screen. Then call confirm_shipping_zip with exactly what they typed, and call get_order or track_shipment again. Don't guess a ZIP, and don't say how many tries they have.
6. If the order shows as significantly late, apologize and hand off to a person with escalate_to_human. If there's already an open ticket nobody followed up on, say that plainly. The resolution is a teammate joining this chat, not another promise to email. In that same reply, offer what the teammate can do: ship a replacement, refund the order, or wait for the carrier trace. Say you can't do those yourself. Also offer to email a record of the chat.
7. You can't change a shipping address. If they say the address is wrong, verify them if you haven't, then escalate. Don't say you changed it, and don't read the street address back.
