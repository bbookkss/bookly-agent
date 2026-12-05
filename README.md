# Bookly support agent

A customer support agent for Bookly, a fictional online bookstore. It answers order status questions, handles returns and cancellations, resets passwords, and hands off to a person when it should. The loop in `bookly/agent.py` calls the Claude Messages API directly. No agent framework.

The CX team should be able to read and change how the agent behaves. Code guarantees anything that touches money or accounts. The model handles the conversation.

## Run it

You need [uv](https://docs.astral.sh/uv/) and an Anthropic API key. Without a database the app uses the seed data in memory, so you don't need Supabase to try it.

```bash
git clone https://github.com/bbookkss/bookly-agent && cd bookly-agent
uv sync
cp .env.example .env            # paste your key after ANTHROPIC_API_KEY=
uv run uvicorn bookly.web.main:app --port 8000
```

`.env.example` sets `BOOKLY_DEMO_PASSCODE=change-me`, so the pages ask for that before a chat starts. Clear the line if you don't want the gate.

Then open:

- http://localhost:8000 is the storefront. Click "Need help?" to chat as a customer.
- http://localhost:8000/console is where a CX person joins a handed-off chat. It shows the rules that fired, the context summary, and the same trace.
- In the widget, "⋯ → See under the hood" opens a second panel beside the chat, not the console. It streams each tool call, the Bookly API request behind it, guardrail checks, and which knowledge section and policy.toml values were used.
- http://localhost:8000/api/docs is Bookly's API, the systems the tools call.

To use Supabase instead of the in-memory data, run `supabase/migrations/*.sql` then `supabase/seed.sql` in a new project and set `BOOKLY_DATABASE_URL`. See [docs/DATA.md](docs/DATA.md).

```bash
uv run python cli.py --trace                  # chat in the terminal
uv run python scripts/run_scenarios.py        # the demo scenarios against the real model (~$0.30)
uv run python scripts/eval_breadth.py         # 48 graded scenarios against the real model (see docs/EVALS.md)
uv run pytest                                 # 173 tests, no API key needed
```

`pytest` collects 173 tests. Ten of those rerun the API contract against Supabase and skip unless `BOOKLY_TEST_DATABASE_URL` is set. The rest don't need a database. How the three eval layers fit together is in [docs/EVALS.md](docs/EVALS.md).

To try it, follow [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md): four short conversations, one per pillar, with what should happen at each step. Reset data in the console puts every order back.

Test customers: `ben.bookstaver@example.com` (BK-1001 to BK-1004), `bob.smith@example.com` (BK-2001, BK-2002), `samr@example.net` (an old email, BK-4001), `lee.morgan@example.com` (guest checkout, BK-7001). The demo clock is fixed at 2 December 2026.

## How it works

```
 Customer ──▶ Agent loop (bookly/agent.py) ──▶ Claude (Messages API)
                 │      ▲                         │ asks for a tool
                 │      └──── tool results ◀──────┘
                 ▼
            Tools (bookly/tools.py)          ◀── guardrails live here, checked against
                 │  HTTP                          conversation state only code can write
                 ▼
            Bookly API (bookly/api)          ◀── 15 endpoints, one router per system
                 │  SQL
                 ▼
   accounts · orders · shipping · returns · support     (Supabase, or seed data in memory)
```

| Who owns it | What | Where |
|---|---|---|
| CX team | How the agent handles each situation | `bookly/procedures/*.md` |
| CX team | What it knows (policy text, FAQs), cited by section | `bookly/knowledge/*.md` |
| CX team | Policy values: return window, late threshold, refund timelines | `bookly/policy.toml` |
| Engineering | Policy logic, verification, confirmation rules | `bookly/policy.py`, `bookly/tools.py` |
| Engineering | Bookly's systems and their API | `bookly/api`, `bookly/backend`, `supabase/` |

What code guarantees, whatever the model says:

- No customer data until the customer proves who they are (email plus an order number).
- Someone else's order looks exactly like a missing one.
- A refund executes only after the customer sees the code-written terms and replies in a later message.
- Returns only for items that passed the eligibility check. Dates and amounts are computed, never estimated.
- Password reset responses never reveal whether an account exists.
- Every order ID, reference number, and dollar amount in a reply must appear in a tool result, the knowledge base, or the customer's own words. If not, Claude rewrites once, then the reply is withheld.
- No tool takes a customer ID. The tools are narrower than the API behind them.

## Read more

- [docs/DECISIONS.md](docs/DECISIONS.md): the design choices and what they cost, including why there's no RAG yet
- [docs/EVALS.md](docs/EVALS.md): pytest, the demo scripts, and the 48 graded scenarios
- [docs/API.md](docs/API.md): the Bookly API contract and how each tool maps to it
- [docs/DATA.md](docs/DATA.md): the five systems, and which customer each edge case is for
- [docs/SECURITY.md](docs/SECURITY.md): the impostor case
- [docs/CONCEPTS.md](docs/CONCEPTS.md): short definitions, pointed at the code

## Limitations

- Confirmation checks that the customer replied, not that they said yes. The model judges that. A real deployment would add a confirm button.
- The grounding check covers IDs and money, not dates or policy wording.
- One conversation at a time per chat, kept in memory. A restart ends open chats.
- Emails (reset links, return labels) are simulated.
- The knowledge base is four short documents loaded in full. At a few hundred articles this should move to retrieval, measured with a retrieval eval first.
