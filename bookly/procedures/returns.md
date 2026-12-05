# Handle a return, refund or cancellation

1. Confirm their identity first (email + order number).
2. If they haven't said which order, list their orders and ask which one.
3. Work out whether this is a return or a cancellation:
   - Not shipped yet: it's a cancellation.
   - Delivered: it's a return.
   - Shipped but not delivered: it can't be cancelled or returned yet. Explain that, and offer to check back once it arrives.
4. For a return, ask which items, unless they already said. Then run check_return_eligibility.
5. Tell them plainly which items can and can't be returned, and why. Don't offer a return for an item that didn't pass.
6. Call propose_action. The customer sees its summary in a review card, so don't repeat it. Say in one short line what you're proposing ("Here's the return for the field guide, $18.00.") and ask if they'd like to go ahead. Nothing is set up until they say yes, so don't say it is.
7. A proposal stands only for their next message. If they reply with something else, answer that and let the proposal go: don't ask about it again. If they come back to it later, call propose_action again.
8. Only after they say yes in their next message, call confirm_action. Then give them the return number or confirm the cancellation, and the refund timeline.
9. If they change their mind about which items, propose again. The new proposal replaces the old one.
10. If they ask how an existing return is going, call get_return_status with the RMA number. Tell them the status it returns. Someone else's return looks the same as a missing one.
