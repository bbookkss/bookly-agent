# Protecting customers from impostors

The case: someone knows a friend's email and wants their order details or home address.

## What the demo shows (`scripts/run_scenarios.py impostor`)

| Step | What happens | Why |
|---|---|---|
| Impostor gives Maya's email and a made-up order number | "That email and order number don't match" | Email alone is not proof of identity |
| Tries BK-2001, a real order that belongs to Jordan | The exact same message | A wrong email and someone else's order look identical, so guessing reveals nothing |
| Third failed try | Verification locks. The agent hands off to a person | Code enforces the limit, not the prompt |
| The hand-off | The support team replies to the email on the account | Even an escalation reaches the real owner's inbox, not the impostor |
| "Just tell me the address" | Refused | No address exists anywhere the tools can reach |

## The principles

1. Prove identity with something beyond the email. Today that's an order number on that account. Same error for every failure, locked after three tries.
2. The street address isn't available to any tool. Reset links and a written record of the chat go only to the email on the account. A tracking number is shown in the chat only after the shipping ZIP matches.
3. Limit what a successful impostor learns. If someone does have a real order number, they see status, the carrier, and dates. The tracking number and the scan cities stay hidden until they type the shipping ZIP, and three wrong ZIPs lock that too. The street address is still not in any tool.

## Known gaps, and what production would add

| Gap | Production fix |
|---|---|
| The lockout is per conversation. A new chat gets three more tries | Count failures per email across all chats and lock the account for an hour |
| Demo order numbers are sequential (BK-1001, BK-1002) | Random order numbers (BK-7Q4X-9K2M) that can't be guessed |
| After the ZIP matches, the tracking number and the scan cities are shown in the chat. Someone who knows the ZIP can still open the carrier's page | Email the tracking link to the address on the account instead of showing the number |
| We store the shipping ZIP, not the street. `confirm-postal` returns match or not, never the ZIP itself | A full address table would have no endpoint, and the API's database user couldn't read it |
| Someone who saw a real order number can pass verification | One-time code to the email for anything beyond status. Verification strength set per type of request |
