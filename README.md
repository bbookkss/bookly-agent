# Bookly support agent

A customer support agent for Bookly, a fictional online bookstore. It answers order status
questions, handles returns and cancellations, resets passwords, and hands off to a person when
it should. Built directly on the Claude Messages API with a hand-written agent loop: no agent
framework, no managed platform.

**The thesis:** the CX team should be able to read and change how the agent behaves; code should
guarantee anything that touches money or accounts; the model should handle the conversation.

## Run it

You need [uv](https://docs.astral.sh/uv/) and an Anthropic API key. Nothing else: without a
database the app uses the seed data in memory, so no Supabase is needed.

```bash
git clone https://github.com/bbookkss/bookly-agent && cd bookly-agent
uv sync
cp .env.example .env            # then paste your key after ANTHROPIC_API_KEY=
uv run uvicorn bookly.web.main:app --port 8000
```

Then open:

| Page | What it is |
|---|---|
| http://localhost:8000 | **The Bookly storefront.** Click "Need help?" in the corner to chat as a customer. |
| http://localhost:8000/console | **Under the hood.** The same agent with every Claude call, tool call, API request and guardrail visible. In the widget, "⋯ → See under the hood" opens your current conversation here. |
| http://localhost:8000/api/docs | Bookly's API (the systems the agent's tools call), interactive. |

To use Supabase instead of the in-memory data, run `supabase/migrations/*.sql` then
`supabase/seed.sql` in a new project and set `BOOKLY_DATABASE_URL` (see [docs/DATA.md](docs/DATA.md)).

Other ways in:

```bash
uv run python cli.py --trace                  # chat in the terminal
uv run python scripts/run_scenarios.py        # the demo scenarios against the real model (~$0.30)
uv run python scripts/eval_breadth.py         # 39 graded scenarios against the real model (~$0.85)
uv run pytest                                 # 151 tests, no API key or database needed
```

Test customers: `maya.chen@example.com` (BK-1001 to BK-1004), `jordan.patel@example.com`
(BK-2001, BK-2002), `samr@example.net` (an old email, BK-4001), `lee.morgan@example.com`
(guest checkout, BK-7001). The demo clock is fixed at 2 December 2026.

## How it works

```
 Customer ──▶ Agent loop (bookly/agent.py) ──▶ Claude (Messages API)
                 │      ▲                         │ asks for a tool
                 │      └──── tool results ◀──────┘
                 ▼
            Tools (bookly/tools.py)          ◀── guardrails live here, checked against
                 │  HTTP                          conversation state only code can write
                 ▼
            Bookly API (bookly/api)          ◀── 13 endpoints, one router per system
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

**What code guarantees, whatever the model says:**

- No customer data until the customer proves who they are (email plus an order number).
- Someone else's order looks exactly like a missing one.
- A refund executes only after the customer sees the code-written terms and replies in a later message.
- Returns only for items that passed the eligibility check; dates and amounts are computed, never estimated.
- Password reset responses never reveal whether an account exists.
- Every order ID, reference number and dollar amount in a reply must appear in a tool result,
  the knowledge base, or the customer's own words. If not, Claude rewrites once, then the reply is withheld.
- No tool takes a customer ID. The tools are deliberately narrower than the API behind them.

## Read more

- [docs/DECISIONS.md](docs/DECISIONS.md): every design choice, what it traded off, and why (including why no RAG yet)
- [docs/API.md](docs/API.md): the Bookly API contract and how each tool maps to it
- [docs/DATA.md](docs/DATA.md): the five systems and the customer each edge case exists for

## Limitations

- Confirmation checks that the customer replied, not that they said yes; the model judges that. A real deployment would add a confirm button.
- The grounding check covers IDs and money, not dates or policy wording.
- One conversation at a time per chat, kept in memory; a restart ends open chats.
- Emails (reset links, return labels) are simulated.
- The knowledge base is four short documents loaded in full. At a few hundred articles this should move to retrieval, measured with a retrieval eval first.
