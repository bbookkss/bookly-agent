# Concepts, explained with this codebase

Interview prep. Each concept is defined in plain English, then pointed at the exact place it lives
here, so any answer can be backed by "let me show you."

## Turn

One customer message, plus everything the agent does before replying: it may call the model
several times and run several tools, then it sends one reply. The next customer message starts a
new turn.

Here: `ConversationState.begin_turn()` in `bookly/state.py` counts turns. The count is a safety
mechanism, not just bookkeeping. `confirm_action` refuses to run in the same turn its proposal was
made (`bookly/tools.py`), which means a customer message must arrive between "here's what I'll
do" and "done." That is how code knows the customer saw the summary.

Inside one turn there can be several **model calls** (sometimes called steps or iterations). The
agent loop calls the model, runs any tools it asked for, sends the results back, and repeats until
the model replies with text instead of a tool request.

## Tool

A function the model can ask the code to run. The model never runs anything itself. It writes a
request ("call `get_order` with `BK-1002`"), the code decides whether to run it, runs it, and hands
back the result.

Here: `TOOL_SCHEMAS` in `bookly/tools.py` is the menu the model sees (name, description,
inputs). `HANDLERS` is the code that actually runs. `run_tool` sits between them and is where the
guardrails live. Because the code is the one doing the running, the code gets the final say.

## Guardrail

A rule enforced by code no matter what the model asks for. Contrast with a prompt instruction,
which the model *usually* follows. In this agent, guardrails cover anything touching money or
accounts: verification before data access, eligibility before returns, confirmation before
execution. The prompt explains the rules too, so the model behaves well, but if it doesn't, the
tool refuses and returns an error code the model can recover from.

## State (memory)

What the agent remembers across turns. There are two kinds:

- **Conversation history**: the messages themselves, resent to the model each turn. The model reads it.
- **Conversation state**: facts held in code (`ConversationState`): who is verified, which items
  passed the eligibility check, which proposals are pending. The model can't edit it, which is why
  guardrails check it instead of checking what the model *says* happened.

## Knowledge base

The documents the agent answers policy questions from: `bookly/knowledge/*.md`. Answers should come
from these documents rather than the model's general knowledge, and the agent cites the section it
used, so a wrong answer can be traced to a doc and fixed by the CX team.

## RAG (retrieval-augmented generation)

Searching the knowledge base for the few relevant passages and putting only those in the prompt.
It's needed when the knowledge base is too big to send whole. This agent doesn't use it yet (the
docs are small). See decision 6 in `DECISIONS.md` for the options compared and when to switch.

## Procedure

Plain-language instructions for how to handle a type of request ("for a return: verify, find the
order, check eligibility, propose, wait for yes"): `bookly/procedures/*.md`. They are written for
the CX team to read and edit, and are loaded into the system prompt. Decagon's version of this idea
is the AOP (Agent Operating Procedure).

## Prompt caching

The system prompt (procedures + knowledge) is identical on every request, so the API can store it
and reuse it. Cached input is cheaper and faster than fresh input. This is what makes "send the
whole knowledge base every time" affordable.

## Grounding

Checking that what the agent says is backed by something it actually saw. Here: if a reply mentions
an order ID or dollar amount that never appeared in a tool result or knowledge doc, the agent is
asked to revise once before the customer sees it.

---

## Live-build recipe: add a new tool

Likely asks: "add an exchange flow", "let customers change their shipping address", "add an order
note."

1. **Rule first.** If it touches money or accounts, write the decision as a pure function in
   `bookly/policy.py` and test it in `tests/test_policy.py`.
2. **Schema.** Add an entry to `TOOL_SCHEMAS` in `bookly/tools.py`: name, a description written
   for the model (when to use it, what not to do), and its inputs.
3. **Handler.** Write the function in `bookly/tools.py` and register it in `HANDLERS`. If it reads
   customer data, add its name to `REQUIRES_VERIFICATION`. If it changes anything, route it
   through `propose_action` / `confirm_action` instead of executing directly.
4. **Procedure.** Tell the agent when to use it in `bookly/procedures/`.
5. **Test.** `tests/test_tools.py`: one happy path, one refused path. `uv run pytest`.

`test_every_schema_has_a_handler` fails if step 2 and step 3 get out of sync.
