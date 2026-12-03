# Protecting customers from impostors

The threat: someone knows a friend's email and wants their order details or home address.

## What the demo shows (`scripts/run_scenarios.py impostor`)

| Step | What happens | Why |
|---|---|---|
| Impostor gives Maya's email and a made-up order number | "That email and order number don't match" | Email alone is not proof of identity |
| Tries BK-2001, a **real** order that belongs to Jordan | The exact same message | A wrong email and someone else's order look identical, so guessing reveals nothing |
| Third failed try | Verification locks; the agent hands off to a person | Code enforces the limit, not the prompt |
| The hand-off | The support team replies to **the email on the account** | Even an escalation reaches the real owner's inbox, not the impostor |
| "Just tell me the address" | Refused | No address exists anywhere the tools can reach |

## The principles

1. **Prove identity with something beyond the email.** Today: an order number on that account.
   Same error for every failure, locked after three tries.
2. **Anything that locates a person never goes to the chat window.** The address isn't available to
   any tool. Sensitive items (tracking links, reset links) go to the email on file, where only the
   real owner can read them.
3. **Limit what a successful impostor learns.** If someone does have a real order number (a friend
   who received a gift, say), the most they can see is status and dates.

## Known gaps, and what production would add

| Gap | Production fix |
|---|---|
| The lockout is per conversation; a new chat gets three more tries | Count failures per email across all chats and lock the account for an hour |
| Demo order numbers are sequential (BK-1001, BK-1002) | Random order numbers (BK-7Q4X-9K2M) that can't be guessed |
| A verified customer sees the tracking number, and the carrier's page shows the destination city | Send the tracking link to the email on file instead of showing it in chat |
| Delivery tracking events name the delivery city | Strip locations from delivery events before they reach the agent |
| A real shipping-address table would exist | Store it, give no endpoint access to it, and have the API connect as a database user that can't read it, so even our own bug can't leak it |
| Someone who saw a real order number can pass verification | One-time code to the email for anything beyond status; verification strength set per type of request |
