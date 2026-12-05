# Decision log

The CX team should be able to read and change how the agent behaves. Code enforces anything that touches money or accounts. The model handles the conversation.

Each note is what I chose, what it cost, and why.

## 0. Who owns what

The split is by who should be able to change each part, not by technical layer.

| Part | File | Owner | Changes without an engineer? |
|---|---|---|---|
| How the agent handles each situation | `bookly/procedures/*.md` | CX team | Yes |
| What the agent knows (policy text, FAQs) | `bookly/knowledge/*.md` | CX team | Yes |
| Policy values (return window, late threshold, refund timelines) | `bookly/policy.toml` | CX team | Yes, within limits code enforces |
| Policy logic, identity checks, confirmation rules | `bookly/policy.py`, `bookly/tools.py` | Engineering | No |
| The conversation itself | the model | n/a | n/a |

The team closest to customers should be able to change how the agent behaves the same day, without a ticket to engineering, and without being able to break something that moves money or exposes an account. That's a different bet from "the vendor builds and maintains it for you." The customer's team owns the agent, and the system makes that safe.

## 1. Policy rules live in code. Policy values live in a file CX owns.

Return eligibility, cancellation, late-shipment detection, and refund amounts are pure functions in `bookly/policy.py`. The model calls `check_return_eligibility` and reads the verdict and reason code. It never applies the 30-day rule itself. The numbers come from `bookly/policy.toml`, which the CX team edits. Code checks every value at startup (window 0 to 365 days, known formats only, and so on) and refuses to start on a bad edit.

The cost is two places to look, the settings file and the logic. CX can change values but not rules. A new kind of item that is returnable only sometimes still needs an engineer.

A model asked "is Nov 1 to Dec 2 within 30 days?" is right most of the time. Most of the time is not good enough for refunds. The functions are unit-tested at the boundaries (day 30 vs day 31, ebooks, already-returned items) and give the same answer every time. Putting the numbers in a checked file keeps CX in control of policy without giving them a way to break it. The knowledge docs read the same values, so what the agent says and what code enforces don't drift apart.

## 2. Code computes dates. The model reads them.

`get_order` returns a `computed` block: days since delivery, return window end date, business days late, cancellable. The demo clock (`BOOKLY_TODAY`) is the only source of "today".

Tool results are bigger because of it. Date arithmetic is a common way for a model to be confidently wrong. Precomputing takes that off its plate, and the fixed clock makes the demo reproducible.

## 3. Guardrails live in the tool layer

Every rule that protects money or accounts is checked inside the tool, against conversation state the model cannot write:

- Customer-data tools refuse until `verify_customer` matches email and order ID.
- Another customer's order returns the same error as a missing order, so the tools can't be used to probe which order IDs exist.
- Verification locks after 3 failures. One verified customer per conversation.
- Returns can only be proposed for items the eligibility check approved in this conversation, and those results are cleared after a return executes.
- `confirm_action` refuses unless the proposal was created in an earlier turn.
- `send_password_reset` gives the same response whether or not the account exists.

That is more code paths, and more error cases for the model to handle. Refusals come back as `{"ok": false, "error": {"code", "message"}}` with a next step, so the model can recover in the conversation.

A prompt instruction is a request. A tool check is a guarantee. Prompt injection or a confused model can't confirm a refund the customer never saw.

## 4. Propose, then confirm, on a later turn

`propose_action` returns a code-generated summary (items, refund, timeline) and a proposal ID. `confirm_action` only works on a later turn, and it re-checks the live order before executing.

Code can tell that the customer replied. It cannot tell that the reply was "yes". That judgment stays with the model. Matching "yes" with a keyword list is brittle ("yeah go for it", "sure, but only the hardcover"). Production would add a confirm button in the UI.

This way the customer sees the exact terms, written by code and not paraphrased by the model, before anything irreversible happens.

## 5. The mock data is built around edge cases

Twelve orders, one customer per awkward case. The list is in [DATA.md](DATA.md): in transit, delivered with several items, past the return window, still cancellable, ebook mixed with a hardcover, a late shipment that already has a ticket, someone else's order, a changed email, an item already returned, two accounts for one person, and a guest checkout.

It is not realistic volume. Every scenario in the demo maps to a tested rule. I'd rather have that than a big catalog that never hits the weird cases.

## 6. No RAG. The whole knowledge base goes in the prompt.

All four knowledge docs are loaded into the system prompt on every request, with prompt caching. No embeddings, no vector database, no retrieval step. The agent cites the section it used.

| Approach | Good at | Fails when | Fit for Bookly today |
|---|---|---|---|
| Full context + prompt caching | Small, stable docs. The model sees every rule, including ones that interact (shipping + returns) | Docs outgrow the context window or the cost budget | Chosen. A few short docs |
| Keyword search (BM25) | Exact terms: SKUs, policy names, error codes | The customer uses different words than the doc ("money back" vs "refund") | Adds a miss case with no upside at this size |
| Embedding search | Paraphrases and fuzzy questions | Exact identifiers, negation ("which items can't I return"), a relevant chunk ranking 4th of the top 3 | Same problem: a new failure mode for coverage we already have |
| Hybrid (BM25 + embeddings + reranker) | Large, varied help centers | More moving parts to tune and evaluate | The right answer at hundreds of articles, not four |

Every request pays for the full knowledge base in input tokens, mostly at the cached rate. That's the right trade while the docs are this short. It does not scale to a large help center, and I don't want to discover that by shipping retrieval and hoping.

I'd switch when one of two things is true. The knowledge no longer fits cheaply in the prompt, which I expect around a few hundred articles, not four. Or the per-turn token cost or the latency crosses a budget I've written down. I don't have that budget yet. I'd set it from a week of real traffic, not from a guess, and I'd switch when we cross it rather than when retrieval starts to sound tidy.

How I'd build it. I'd chunk on the same sections the agent already cites (`Returns and refunds > Return window`, and the rest), so a citation means the same thing before and after. Search would be hybrid: keyword plus a vector index, using pgvector in the Supabase project we already have. The policy numbers stay in `policy.toml` and are filled into the docs by code. They are never retrieved. A search index that can hand back a stale "30 days" is worse than no search.

How I'd measure it. I'd write the eval before any retrieval code. A gold set of customer questions, each mapped to the section that answers it, seeded from the graded breadth scenarios in `scripts/eval_breadth.py`. For each question I'd score two things: whether the right section comes back in the top k, and whether the citation on the final reply is the right one. Today's setup, loading every doc, is the baseline. Retrieval has to match that baseline on the gold set before it ships. If it misses a section the full prompt gets right, it isn't ready.

## 7. A hand-written loop on the Messages API

`bookly/agent.py` calls `messages.create` directly, runs tools through `run_tool`, and loops until Claude replies in text. No agent framework, no SDK tool runner, no Managed Agents.

We own the edge cases a framework would usually cover: a reply cut off mid tool call, a refusal, an API outage, a runaway loop. Each one has a test.

The guardrails depend on knowing exactly where a turn starts and ends, and the demo needs a trace of every step. Owning the loop makes both of those obvious. It's also what the brief asks for.

A few details that matter:

- History is append-only. Earlier messages are never edited. That keeps the prompt cache valid, and it's required for passing thinking blocks back.
- All tool results go back in one message, so Claude keeps making parallel calls.
- Caps live in `bookly/limits.py`: model calls per turn, turns per conversation, message length. A loop that never ends costs money and never answers.
- Tests use a fake Claude (`tests/fake_llm.py`) that enforces the API's message rules, so a broken history fails a test instead of a live demo.

## 8. Grounding check on IDs and dollar amounts

Before a reply goes out, code checks that every order ID, reference number, and dollar amount in it appeared in a tool result, the knowledge base, or the customer's own messages. If not, the draft is discarded and Claude gets one chance to rewrite it. If the rewrite still fails, the customer gets a safe "I couldn't double-check that" reply instead of an unverified number.

It only checks things that look like IDs and money. A wrong date or a wrong policy statement in words gets through. Catching those needs an LLM judge or sampling for a person to review, which costs latency and money on every reply.

Wrong money and wrong order numbers are the damaging mistakes in support, and they're the easy ones to check with a regular expression. Cheap, deterministic, and it doesn't block a correct reply.

## 9. Tools call an API, never the database

Bookly's data lives in five systems (accounts, orders, shipping, returns, support), each its own Postgres schema behind its own API router. The agent's tools make HTTP calls to that API. They never hold a database connection. Only `accounts` stores emails. Everything else links by customer ID.

The cost is more code (a router per system) and an extra hop per tool call. One `get_order` now assembles an order from three systems.

This is how a real deployment works. The agent gets API access to a retailer's systems, not a database login. It also gives three layers, each catching a different failure:

| Layer | Stops |
|---|---|
| Tool (no customer ID parameter, verification required) | Claude asking for another customer's data |
| Endpoint (one fixed query, only the parameters it defines) | Any request nobody designed for, including injection |
| Database (locked to the API; "an item can only be returned once") | A bug in our own code, or anyone going around the API |

Prompt injection can change what Claude says. It can't change what the tools allow.

Who enforces a rule follows who would own it at a real company. Data-integrity rules ("can't return an item twice", "only processing orders can be cancelled") live in the API, because every app has to respect them. Support policy (30 days, ebooks, the late threshold) stays in the agent's policy layer, because the CX team tunes it. Swapping one system for the real vendor means replacing one router.

## 10. Identity is messier than one email

Verification matches current and past emails, supports guest checkout (an order with no account), and never merges two accounts that belong to the same person. An old email verifies, and the agent tells the customer where confirmations now go, masked (`s***@example.com`). Guests can check status and tracking. Returns and cancellations for guest orders go to a person.

These are the cases that break support bots in production: the customer who changed email, the one who checked out as a guest, the one with a work account and a personal account. Each has a customer in the seed data and a test.

## 11. Read the file before asking the customer to repeat themselves

Verification returns the customer's open tickets. The agent acknowledges an earlier contact ("I can see you contacted us on November 24") instead of making the customer explain again. A repeat hand-off adds to the open ticket instead of opening a second one.

The most frustrating support experience is repeating yourself. The data is already there. Reading it up front costs one API call.

## 12. A promotion is the same pattern as a return

WINTER15 (15% off physical books on orders placed Nov 27 to Dec 7, $30 minimum, applicable up to 7 days after ordering) lives in three places, same as returns:

| Piece | Where | Who changes it |
|---|---|---|
| The words the agent says and cites | `knowledge/payments.md`, "Current promotion" | CX team |
| The numbers (code, percent, dates, minimum) | `policy.toml` `[promotion]`, checked at startup | CX team |
| The decision (does this order qualify, and for how much) | `policy.check_promotion`, via the `check_promotion` tool | Engineering |

The docs read their numbers from the same file the code enforces, so a CX edit changes what the agent says and what it does together. Claude explains the policy. It never decides it. The money moves only through propose, then confirm on the customer's next message.

## Assumptions

- Returns are whole line items (a qty of 2 returns both copies).
- Original shipping is not refunded on returns. Cancellations refund everything, including shipping.
- Business days skip weekends but not holidays.
- Ebooks are never returnable through the agent. A person can make an exception via escalation.
