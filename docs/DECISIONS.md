# Decision log

Thesis: the CX team should be able to read and change how the agent behaves; code enforces anything
touching money or accounts; the model handles the conversation.

Each entry: what I chose, what I traded off, why.

## 0. Who owns what

The agent is split by who should be able to change each part, not by technical layer.

| Part | File | Owner | Changes without an engineer? |
|---|---|---|---|
| How the agent handles each situation | `bookly/procedures/*.md` | CX team | Yes |
| What the agent knows (policy text, FAQs) | `bookly/knowledge/*.md` | CX team | Yes |
| Policy values (return window, late threshold, refund timelines) | `bookly/policy.toml` | CX team | Yes, within safe limits code enforces |
| Policy logic, identity checks, confirmation rules | `bookly/policy.py`, `bookly/tools.py` | Engineering | No |
| The conversation itself | the model | n/a | n/a |

**Why:** The team closest to customers should be able to change how the agent behaves the same
day, without a ticket to engineering, and without being able to accidentally break anything that
moves money or exposes an account. That is a different bet from "the vendor builds and maintains
it for you": the customer's team owns the agent, and the system makes that safe.

## 1. Policy rules live in code; policy values live in a CX-owned file

**Chose:** Return eligibility, cancellation, late-shipment detection and refund amounts are pure
functions in `bookly/policy.py`. The model calls `check_return_eligibility` and reads the verdict
and reason code; it never applies the 30-day rule itself. The numbers those functions use come
from `bookly/policy.toml`, which the CX team edits. Code validates every value at startup
(window 0 to 365 days, known formats only, and so on) and refuses to start on a bad edit.

**Traded off:** Two places to look (the settings file and the logic) instead of one. The CX team
can change *values* but not *rules*: making a new kind of item conditionally returnable still
needs an engineer.

**Why:** A model asked "is Nov 1 to Dec 2 within 30 days?" is right most of the time. "Most of the
time" is not acceptable for refunds. Pure functions are unit-tested at the boundaries (day 30 vs
day 31, ebooks, already-returned items) and give the same answer every time. Pulling values into
a validated file keeps the CX team in control of policy without giving them a way to break it,
and the knowledge docs read the same values, so what the agent *says* and what code *enforces*
can't drift apart.

## 2. Code computes dates; the model reads them

**Chose:** `get_order` returns a `computed` block: days since delivery, return window end date,
business days late, cancellable. The demo clock (`BOOKLY_TODAY`) is the only source of "today".

**Traded off:** Larger tool results.

**Why:** Date arithmetic is a common source of confident wrong answers. Precomputing removes it
from the model's job, and the fixed clock makes the demo reproducible.

## 3. Guardrails enforced in the tool layer

**Chose:** Every rule that protects money or accounts is checked inside the tool, against
conversation state the model cannot write:

- Customer-data tools refuse until `verify_customer` matches email and order ID.
- Another customer's order returns the same error as a missing order, so tools can't be used to
  probe which order IDs exist.
- Verification locks after 3 failures; one verified customer per conversation.
- Returns can only be proposed for items the eligibility check approved in this conversation, and
  those results are cleared after a return executes.
- `confirm_action` refuses unless the proposal was created in an earlier turn.
- `send_password_reset` gives an identical response whether or not the account exists.

**Traded off:** More code paths and more error cases for the model to handle. Guardrail refusals
come back as structured errors (`{"ok": false, "error": {"code", "message"}}`) with a next step,
so the model can recover in the conversation.

**Why:** A prompt instruction is a request; a tool check is a guarantee. Prompt injection or a
confused model can't confirm a refund the customer never saw.

## 4. Two-step propose / confirm across turns

**Chose:** `propose_action` returns a code-generated summary (items, refund, timeline) and a
proposal ID. `confirm_action` only works on a later turn, and re-checks live order state before
executing.

**Traded off:** Code can verify that the customer *replied*, not that the reply was "yes". That
judgment stays with the model. Matching "yes" with a keyword list would be brittle ("yeah go for
it", "sure, but only the hardcover"). Production would add an explicit confirm button in the UI.

**Why:** It guarantees the customer sees the exact terms, written by code and not paraphrased by
the model, before anything irreversible happens.

## 5. Mock data designed around edge cases

**Chose:** Seven orders, each existing to exercise one rule: in transit, delivered multi-item,
past window, cancellable, mixed ebook and hardcover, 11 business days late, plus a second customer
for the cross-account checks.

**Traded off:** Not realistic volume.

**Why:** Depth over breadth. Every scenario in the demo maps to a tested rule.

## 6. No RAG: the whole knowledge base goes in the prompt

**Chose:** All four knowledge docs are loaded into the system prompt on every request, cached with
prompt caching. No embeddings, no vector database, no retrieval step. The agent cites the section
it used.

**Options considered:**

| Approach | Good at | Fails when | Fit for Bookly today |
|---|---|---|---|
| Full context + prompt caching | Small, stable docs. Model sees every rule, including ones that interact (shipping + returns) | Docs outgrow the context window or cost budget | **Chosen.** A few short docs |
| Keyword search (BM25) | Exact terms: SKUs, policy names, error codes | Customer uses different words than the doc ("money back" vs "refund") | Adds a miss case with no upside at this size |
| Embedding search | Paraphrases and fuzzy questions | Exact identifiers, negation ("which items *can't* I return"), a relevant chunk ranking 4th of top 3 | Same: a new failure mode to buy coverage we already have |
| Hybrid (BM25 + embeddings + reranker) | Large, varied help centers | More moving parts to tune and evaluate | Right answer at hundreds of articles, not four |

**Traded off:** Every request pays for the full knowledge base in input tokens (mostly at the
cached rate), and this does not scale to a large help center.

**Why:** Retrieval exists to solve a problem we don't have yet. Every retrieval step adds a failure
mode: the right passage isn't retrieved, and the model answers confidently from the wrong one.
With full context, if the answer is in the docs, the model can see it. The switch point is
measurable: when the knowledge base stops fitting comfortably in the cached prompt, or when cost
per conversation matters more than recall, move to hybrid retrieval and build a retrieval eval
first (question, expected section) so the switch is measured, not assumed.

## 7. A hand-written loop on the Messages API

**Chose:** `bookly/agent.py` calls `messages.create` directly, runs tools through `run_tool`, and
loops until Claude replies in text. No agent framework, no SDK tool runner, no Managed Agents.

**Traded off:** About 150 lines we maintain, including edge cases a framework would handle (a reply
cut off mid tool call, a refusal, an API outage, a runaway loop). Each one has a test.

**Why:** The guardrails depend on knowing exactly where a turn starts and ends, and the demo needs a
trace of every step. Owning the loop makes both trivial and visible. It's also what the brief asks for.

Details that matter:
- **Append-only history.** Earlier messages are never edited. That keeps the prompt cache valid
  and is required for passing thinking blocks back.
- **All tool results in one message,** so Claude keeps making parallel calls.
- **Caps everywhere** (`bookly/limits.py`): model calls per turn, turns per conversation, message
  length. A loop that never ends costs money and never answers.
- **A fake Claude for tests** (`tests/fake_llm.py`) that enforces the API's message rules, so a
  broken history fails a test instead of a live demo.

## 8. Grounding check on IDs and dollar amounts

**Chose:** Before a reply goes out, code checks that every order ID, reference number and dollar
amount in it appeared in a tool result, the knowledge base, or the customer's own messages. If not,
the draft is discarded and Claude gets one chance to rewrite it. If the rewrite still fails, the
customer gets a safe "I couldn't double-check that" reply instead of an unverified number.

**Traded off:** It only checks things that look like IDs and money. A wrong date or a wrong policy
statement in words passes. Catching those needs an LLM judge or sampling for human review, which
costs latency and money on every reply.

**Why:** Wrong money and wrong order numbers are the most damaging hallucinations in support, and
they're the easiest to check with a regular expression. Cheap, deterministic, and it never blocks a
correct reply.

## 9. Tools call an API, never the database

**Chose:** Bookly's data lives in five systems (accounts, orders, shipping, returns, support), each
its own Postgres schema behind its own API router. The agent's tools make HTTP calls to that API;
they never hold a database connection. Only `accounts` stores emails; everything else links by
customer ID.

**Traded off:** More code (a router per system) and an extra hop per tool call. A single
`get_order` now assembles one order from three systems.

**Why:** It's how a real deployment works: the agent gets API access to a retailer's systems, not a
database login. It also gives three layers of protection, each catching a different failure:

| Layer | Stops |
|---|---|
| Tool (no customer ID parameter, verification required) | Claude asking for another customer's data |
| Endpoint (one fixed query, only the parameters it defines) | Any request nobody designed for, including injection |
| Database (locked to the API; "an item can only be returned once") | A bug in our own code, or anyone going around the API |

Prompt injection can change what Claude *says*; it can't change what the tools *allow*.

Who enforces which rule follows who would own it at a real company: data-integrity rules ("can't
return an item twice", "only processing orders can be cancelled") live in the API, because every
app must respect them. Support policy (30 days, ebooks, the late threshold) stays in the agent's
policy layer, because the CX team tunes it. Swapping one system for the real vendor means
replacing one router.

## 10. Identity is messier than one email

**Chose:** Verification matches current and past emails, supports guest checkout (an order with
no account), and never merges two accounts that belong to the same person. An old email verifies,
and the agent tells the customer where confirmations now go, masked (`s***@example.com`). Guests
can check status and tracking; returns and cancellations for guest orders go to a person.

**Why:** These are the cases that break support bots in production: the customer who changed
email, the one who checked out as a guest, the one with a work and a personal account. Each has a
customer in the seed data and a test.

## 11. Read the file first

**Chose:** Verification returns the customer's open tickets. The agent acknowledges an earlier
contact ("I can see you contacted us on November 24") instead of making the customer explain
again, and a repeat hand-off adds to the open ticket instead of opening a second one.

**Why:** The most frustrating support experience is repeating yourself. The data is already
there; reading it up front costs one API call.

## 12. A promotion shows where policy lives

**Chose:** WINTER15 (15% off physical books on orders placed Nov 27 to Dec 7, $30 minimum,
applicable up to 7 days after ordering) lives in three places, the same pattern as returns:

| Piece | Where | Who changes it |
|---|---|---|
| The words the agent says and cites | `knowledge/payments.md`, "Current promotion" | CX team |
| The numbers (code, percent, dates, minimum) | `policy.toml` `[promotion]`, validated at startup | CX team |
| The decision (does this order qualify, how much) | `policy.check_promotion`, via the `check_promotion` tool | Engineering |

The docs read their numbers from the same file the code enforces, so a CX edit changes what the
agent says and what it does together. Claude explains the policy; it never decides it. The money
moves only through propose, then confirm on the customer's next message.

## Assumptions

- Returns are whole line items (a qty of 2 returns both copies).
- Original shipping is not refunded on returns; cancellations refund everything including shipping.
- Business days skip weekends but not holidays.
- Ebooks are never returnable through the agent (a human can make exceptions via escalation).
