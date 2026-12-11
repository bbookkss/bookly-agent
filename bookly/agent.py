"""The agent loop. Hand-written on the Claude Messages API: no agent framework, no tool runner.

One call to Agent.respond() is one TURN: one customer message in, one reply out. Inside a turn:

    1. Count the turn (confirm_action's "earlier turn" rule depends on this).
    2. Call Claude with the cached system prompt, the tools, and the conversation so far.
    3. If Claude asks for tools: run each through tools.run_tool (where the guardrails live),
       send all results back in one message, and go to 2. Capped at MAX_MODEL_CALLS_PER_TURN.
    4. When Claude replies in text: run the grounding check. If the reply mentions an order ID or
       dollar amount nobody supplied, ask for one revision.
    5. Return the reply plus a trace of everything that happened, for the "under the hood" panel.

History is append-only: earlier messages are never edited or removed, which keeps the prompt cache
valid and is required for thinking blocks to be passed back.
"""

# ---------------------------------------------------------------------------
# Map of this file. It's the conductor, and three parts do the real work:
#   1. Setup, once per chat ............ __post_init__ (line 161)
#   2. One customer message ............ respond (line 213)
#        checks -> Claude <-> tools (the loop, line 313) -> fact-check (line 368) -> reply
#   3. One tool request from Claude .... _run_tool (line 727)
# The rest is small helpers for those three, plus notes for the under-the-hood panel.
# ---------------------------------------------------------------------------

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Protocol

import anthropic

from bookly import config, escalation, grounding, limits, policy
from bookly.knowledge import load_knowledge
from bookly.prompt import build_system_prompt
from bookly.state import ConversationState
from bookly.client import BooklyClient
from bookly.tools import normalize_order_id, TOOL_SCHEMAS, ToolContext, run_tool

_CITE = re.compile(r"\(Source:\s*([^,)]+?)\s*,\s*([^)]+?)\s*\)")


# Cost: _run_tool (line 727) reads these two lists. The same lookup twice in one chat
# gets the saved answer with no API call, and a confirmed change wipes the saved answers.
# Read-only lookups. A repeat with the same inputs is answered from this chat's context.
_CONTEXT_TOOLS = frozenset(
    {"get_order", "list_orders", "track_shipment", "check_return_eligibility", "check_promotion", "get_return_status"}
)
# Anything that changes orders, returns or refunds makes earlier lookups stale.
_CHANGES_DATA = frozenset({"confirm_action"})


def _citations(text: str) -> list[dict]:
    """(Source: Returns and refunds, Return window; Payments, Where refunds go) -> one entry per section."""
    out = []
    for inner in re.findall(r"\(Source:\s*([^)]*)\)", text):
        for part in inner.split(";"):
            doc, _, section = part.partition(",")
            if doc.strip() and section.strip():
                out.append({"doc": doc.strip(), "section": section.strip()})
    return out


def _strip_citations(text: str) -> str:
    """Citations go to the under-the-hood panel, not the customer."""
    text = re.sub(r"[ \t]*\(Source:[^)]*\)\.?", "", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
_ZIP_FOR = re.compile(r"shipping ZIP for (BK-\d+) is (\d{5})", re.IGNORECASE)
_CHOICE = (
    ("replacement", re.compile(r"\b(replacement|replace( it| the order| my order)?)\b", re.IGNORECASE)),
    ("refund", re.compile(r"\b(refund|money back)\b", re.IGNORECASE)),
    ("trace", re.compile(r"\b(wait for the carrier|carrier trace)\b", re.IGNORECASE)),
)
# Handoff: while a teammate is on the way, Claude only gets these two tools (see _request,
# line 192). It can note the customer's choice or email a record, nothing else.
_LIMITED_TOOLS = frozenset({"send_conversation_record", "note_handoff_choice"})
_LIMITED_NOTE = (
    "A teammate is joining this chat and can already see it. Until they arrive, stay and help the customer choose. "
    "Call note_handoff_choice when they pick a replacement, a refund, or waiting for the carrier trace. "
    "Call send_conversation_record if they want an email copy. It goes only to the email on the account, so never "
    "ask which address to use. Answer a simple question from the conversation so far. "
    "Do not start a return, cancel an order, change an address, or share a tracking number. "
    "A teammate carries out a replacement or a refund; you do not. "
    "Do not say you are waiting for a teammate again; the screen already says that."
)
_RECORD = re.compile(
    r"\b(email me|e-mail me|send me (a |an )?(copy|record|summary)|written record|"
    r"email (me )?(a )?(record|copy|summary)|email (me )?this)\b",
    re.IGNORECASE,
)
# Models that accept the server-side refusal fallback. Others get the plain request.
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Canned replies that code sends when it can't get, or can't trust, Claude's answer. Each one leaves
# the customer a way forward (try again, or a person), never an error screen.
REPLY_REFUSED = "Sorry, I can't help with that one. Is there something about an order or Bookly's policies I can help with?"
REPLY_STUCK = "Sorry, I wasn't able to finish that. Could you try asking again, or I can hand you to a person on the team."
REPLY_UNVERIFIED = "Sorry, I couldn't double-check the details in my answer. Could you ask again, or I can hand you to a person on the team."
REPLY_API_ERROR = "Sorry, I'm having trouble connecting right now. Please try again in a moment."
REPLY_TOO_LONG = "That message is a bit long for me. Could you shorten it?"
REPLY_CONVERSATION_LIMIT = "This conversation has reached its length limit. Please start a new chat to continue."


# Tests swap in a fake model here, so the test suite runs without calling the real API.
class LLM(Protocol):
    """Anything with the Messages API create() shape. The real client in production, a fake in tests."""

    def create(self, **kwargs: Any) -> Any: ...


class AnthropicLLM:
    def __init__(self, client: anthropic.Anthropic | None = None):
        # Short-ish timeout and one retry: a customer is waiting on the other end.
        self._client = client or anthropic.Anthropic(timeout=60, max_retries=1)

    def create(self, **kwargs: Any) -> Any:
        if kwargs.get("betas"):
            return self._client.beta.messages.create(**kwargs)
        return self._client.messages.create(**kwargs)


@dataclass
class TurnResult:
    reply: str
    trace: list[dict]
    state: dict
    usage: dict


# ---- The agent: one per chat ------------------------------------------------
# The web app makes a fresh Agent for every new conversation (web/app.py line 59). Inside these
# methods "self" means "this chat's agent": self.state is its clipboard, self.messages its transcript.
@dataclass
class Agent:
    llm: LLM = field(default_factory=AnthropicLLM)
    # The phone line to the Bookly API. Its address and key come from the environment, so nothing
    # secret lives in the code.
    api: BooklyClient = field(default_factory=BooklyClient.from_env)
    state: ConversationState = field(default_factory=ConversationState)
    # The demo clock (config.py). A fixed date keeps return windows and the promo the same every run.
    today: date = field(default_factory=config.today)
    model: str = field(default_factory=config.model_name)
    effort: str = field(default_factory=config.effort)
    # The transcript. Every call to Claude resends all of it (line 317); Claude keeps no
    # memory between calls.
    messages: list[dict] = field(default_factory=list)
    # Fact-check: grounding.check (line 368) compares every ID and dollar amount in a
    # reply against this pile.
    # Everything the agent may quote facts from: tool results, knowledge base, customer text.
    _sources: list[str] = field(default_factory=list)
    # Called with each trace event as it happens (the web widget streams these as progress).
    on_event: Callable[[dict], None] | None = None

    # ---- Setup: runs once, when the chat starts ---------------------------------
    def __post_init__(self) -> None:
        # Build the system prompt once (prompt.py): ground rules, today's date, the playbooks in
        # procedures/ and the help pages in knowledge/, with the policy.toml numbers filled in. It goes out
        # unchanged on every call, which is what keeps it cached.
        self.system_prompt = build_system_prompt(self.today)
        # Per-turn flags, reset at the top of every turn (line 252). _zip_line is a leftover from
        # the removed ZIP check.
        self._limited = False
        self._zip_line = None
        # Fact-check: the help pages go in the pile first, so a number quoted from them counts as real.
        self._sources.extend(d.text for d in load_knowledge())
        # Security: strict tool schemas. Claude can only send the exact inputs each tool lists, with the
        # right types and nothing extra.
        self._tools = [{**schema, "strict": True} for schema in TOOL_SCHEMAS]
        # The ctx box every tool handler gets: ctx.api (the Bookly API), ctx.state (this chat's clipboard)
        # and ctx.today. Every "ctx." you see in tools.py reaches in here.
        self._ctx = ToolContext(api=self.api, state=self.state, today=self.today)
        # Lookups already made in this chat: (tool, args) -> result. Cleared whenever this chat changes data.
        self._context_results: dict[str, dict] = {}

    # -- request -------------------------------------------------------------------

    # What goes to Claude on every call: the model, the cached prompt, the tools, the whole transcript
    # and the effort level. Used by the loop at line 317.
    def _request(self, messages: list[dict]) -> dict:
        req: dict[str, Any] = {
            "model": self.model,
            "max_tokens": limits.MAX_TOKENS,
            # Tools come first in the cache prefix, then this block: both are cached together.
            "system": [{"type": "text", "text": self.system_prompt, "cache_control": {"type": "ephemeral"}}],
            # Handoff: while a teammate is on the way (_limited), only the two handoff tools are offered.
            "tools": [t for t in self._tools if t["name"] in _LIMITED_TOOLS] if self._limited else self._tools,
            "messages": messages,
            "output_config": {"effort": self.effort},
        }
        if self.model in _FALLBACK_MODELS:
            req["betas"] = [_FALLBACK_BETA]
            req["fallbacks"] = "default"
        return req

    def _append_user(self, content: list[dict]) -> None:
        """Append user content, merging into the previous user message if the last turn ended on one."""
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages[-1]["content"].extend(content)
        else:
            self.messages.append({"role": "user", "content": content})

    # -- the turn ------------------------------------------------------------------

    # ---- One customer message (a "turn") ----------------------------------------
    # The order of events: cheap checks in code first (lines 235 to 297), then the
    # loop with Claude and the tools (line 313), then the fact-check (line 368), then the reply.
    def respond(self, customer_text: str) -> TurnResult:
        trace: list[dict] = _LiveTrace(self.on_event)
        usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "model_calls": 0}

        # Every way out of a turn goes through done(): it expires offers the customer didn't say yes to,
        # records what was actually sent, and closes out this turn's panel.
        def done(reply: str) -> TurnResult:
            # A proposal is good for the customer's next message only. If that message wasn't a yes,
            # it expires, so a later "yes" (or a stale button) can't carry out something they turned down.
            for p in self.state.proposals.values():
                if p.status == "pending" and p.created_turn < self.state.turn:
                    p.status = "expired"
            # A system message must be followed by an assistant turn. If the turn ended right after one
            # (a revision that failed or errored), record what the customer was actually sent.
            if self.messages and self.messages[-1]["role"] == "system":
                self.messages.append({"role": "assistant", "content": [{"type": "text", "text": reply}]})
            trace.append({"type": "reply", "text": reply})
            return TurnResult(reply=reply, trace=trace, state=self.state.to_dict(), usage=usage)

        # Limits (limits.py): a too-long message or a too-long chat gets a polite stop here, before any
        # model call, so it costs nothing.
        text = (customer_text or "").strip()
        if len(text) > limits.MAX_MESSAGE_CHARS:
            return done(REPLY_TOO_LONG)
        if self.state.turn >= limits.MAX_TURNS_PER_CONVERSATION:
            return done(REPLY_CONVERSATION_LIMIT)

        # Turns: count this message on the clipboard (state.py). confirm_action uses this number to tell
        # "offered on an earlier message" apart from "offered just now".
        turn = self.state.begin_turn()
        trace.append({"type": "turn", "turn": turn, "customer": text})
        # The customer's words join the transcript, and a few lines down the fact-check pile, so an order
        # number they typed counts as supplied.
        self._append_user([{"type": "text", "text": text}])
        # Sources before this point are policy docs or earlier turns; the rest is what this turn fetched.
        self._turn_start = len(self._sources)
        self._sources.append(text)

        # Reset the per-turn flags.
        self._zip_line = None
        self._limited = False
        # Handoff: a teammate has joined. Claude isn't called at all (_paused, line 424).
        if self.state.human_has_chat:
            zip_result = self._maybe_zip(text, trace)
            sent = self._maybe_record(text, trace)
            return self._paused(trace, done, sent, zip_result)

        # Handoff: a teammate is on the way. Claude stays on, with two tools only (see _request).
        if self.state.handoff and self.state.handoff.get("status") == "waiting":
            # The teammate hasn't joined. The model can note a choice, email a record, and answer
            # a simple question. A bare ZIP still gets the code reply and does not spend a model call.
            self._limited = True
            notes = [_LIMITED_NOTE]
            zip_result = self._maybe_zip(text, trace)
            noted = self._maybe_note_choice(text, trace)
            record = self._maybe_record(text, trace)
            if zip_result is not None:
                notes.append("Shipping ZIP check (run by code from the ZIP they typed): " + json.dumps(zip_result))
            if noted is not None:
                notes.append("Choice already written on the handoff: " + json.dumps(noted))
            if record is not None:
                notes.append("Conversation record (sent only to the email on the account): " + json.dumps(record))
            zip_only = (
                zip_result is not None
                and noted is None
                and not (record and record.get("ok"))
                and (_ZIP_FOR.search(text) or re.fullmatch(r"\d{5}", text))
            )
            if zip_only:
                reply = self._zip_reply(zip_result)
                self.messages.append({"role": "assistant", "content": [{"type": "text", "text": reply}]})
                trace.append({"type": "reply", "text": reply})
                return TurnResult(reply=reply, trace=trace, state=self.state.to_dict(), usage={
                    "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "model_calls": 0,
                })
        else:
            # The normal case. First, code counts frustrated messages (the phrases live in policy.toml).
            if any(p in text.lower() for p in policy.SETTINGS.frustration_phrases):
                self.state.frustration_score += 1
            # Code runs a tool itself when the customer's words are the whole input, like "email me a copy"
            # (_maybe_record, line 514).
            notes = self._automatic(text, trace)
            # Handoff: the five rules in escalation.py run here, in code, before Claude reads the message
            # (_sync_rules, line 530). A rule that fires becomes a note for Claude.
            fresh = self._sync_rules(text, trace)
            note = self._rule_note(fresh)
            if note:
                notes.append(note)
        # Notes from code go in as a system message, so Claude treats them as instructions from Bookly,
        # not as something the customer said.
        if notes:
            self.messages.append({"role": "system", "content": "\n\n".join(notes)})

        # Fact-check: one rewrite allowed per turn. This flag remembers whether it's been used.
        revised = False
        # THE LOOP. Each lap is one call to Claude, and Claude answers one of two ways
        # (response.stop_reason, a field the Claude API sets):
        #   "tool_use": it wants tools. Run them, add the answers to the transcript, go around again.
        #   "end_turn": it wrote a reply. Fact-check it, then send it.
        # Capped at 8 laps (limits.py) so one message can't loop forever or run up the bill.
        for call_no in range(1, limits.MAX_MODEL_CALLS_PER_TURN + 1):
            try:
                # The Claude call: cached prompt + tools + the whole transcript (built by _request,
                # line 185).
                response = self.llm.create(**self._request(self.messages))
            except anthropic.APIError as e:
                trace.append({"type": "error", "where": "model_call", "error": type(e).__name__})
                return done(REPLY_API_ERROR)

            _add_usage(usage, response)
            # Claude's answer is a list of blocks: text, and tool_use "request slips" (.name, .input, .id).
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            said = " ".join(b.text for b in response.content if b.type == "text").strip()
            trace.append({
                "type": "model_call",
                "n": call_no,
                "stop_reason": response.stop_reason,
                "text": said or None,
                "tool_requests": [{"name": t.name, "input": t.input} for t in tool_uses],
                "usage": _usage_dict(response),
            })

            # Security: if the model refuses, the customer gets a canned reply and the refused text never
            # enters the transcript.
            if response.stop_reason == "refusal":
                # Nothing appended: the refused response never enters history.
                return done(REPLY_REFUSED)

            # Claude wants tools. Save its request in the transcript, then hand each slip to _run_tool
            # (line 727), which passes it to the bouncer in tools.py (run_tool, line 1226).
            if response.stop_reason == "tool_use" and tool_uses:
                self.messages.append({"role": "assistant", "content": response.content})
                results = [self._run_tool(t, trace) for t in tool_uses]
                # Back from _run_tool: one answer slip (tool_result) per request, matched up by id.
                # All results go back in ONE user message, so Claude keeps making parallel calls.
                self.messages.append({"role": "user", "content": results})
                # Handoff: re-check the rules with what the tools just found (say, an order that shows delivered
                # when the customer said it never came).
                fresh = self._sync_rules(text, trace)
                note = self._rule_note(fresh)
                if note:
                    self.messages.append({"role": "system", "content": note})
                # Back to the top of the loop: Claude rereads the transcript, now with the answers in it.
                continue

            # Cut off or empty: never send half an answer.
            if response.stop_reason == "max_tokens" or not said:
                # Not appended: a cut-off response can hold a half-written tool call with no result.
                trace.append({"type": "error", "where": "model_call", "error": f"no usable reply ({response.stop_reason})"})
                return done(REPLY_STUCK)

            # A text reply. Check it before the customer sees it.
            # Fact-check (grounding.py): every BK-, RMA- and ESC- number and every dollar amount in the draft
            # has to be in the pile: a tool result, the help pages, or the customer's own words. It catches
            # made-up numbers. A customer's own typo still passes, because they supplied it.
            check = grounding.check(said, self._sources)
            trace.append({"type": "grounding", **check.to_dict(), "revision": revised,
                          "from_context": self._from_context(said)})
            if check.ok:
                # Knowledge: replies cite help-page sections, like (Source: Returns and refunds, Return window).
                # The panel shows the citation; the customer never sees it (_strip_citations).
                cites = _citations(said)
                if cites:
                    trace.append({
                        "type": "knowledge",
                        "loaded": "full",
                        "citations": cites,
                        "note": "The knowledge docs are already in the prompt in full. This is the section the reply cited. Nothing was retrieved.",
                    })
                # Handoff: a rule fired and Claude didn't hand off on its own, so code does it now
                # (_force_escalate, line 593). The handoff line replaces whatever Claude wrote.
                if self._needs_force(trace):
                    self._force_escalate(trace, text)
                    reply = self._with_resolution_offer(self._with_zip(self._handoff_line()))
                    self.messages.append({"role": "assistant", "content": [{"type": "text", "text": reply}]})
                    return done(reply)
                # Passed. Strip the citations, add the replacement/refund/trace offer if a late order was just
                # handed off, save the reply to the transcript and send it.
                said = self._with_resolution_offer(self._with_zip(_strip_citations(said)))
                if self._zip_line:
                    self.messages.append({"role": "assistant", "content": [{"type": "text", "text": said}]})
                else:
                    self.messages.append({"role": "assistant", "content": response.content})
                return done(said)
            # Failed the check. If this was already the rewrite, send the canned REPLY_UNVERIFIED instead
            # of numbers nobody can back up. Otherwise, ask for one rewrite (below).
            if revised:
                # Already revised once and still unsupported: don't send numbers we can't back up.
                # The draft is dropped; done() records the fallback the customer actually saw.
                return done(REPLY_UNVERIFIED)

            # Drop the draft (never shown, never stored) and ask for a revision. The note goes in as a
            # mid-conversation system message: operator authority, and it doesn't touch the cached prefix.
            revised = True
            note = (
                f"Automated check: your draft reply mentioned {check.describe()}, which does not appear in any "
                "tool result, the knowledge base, or the customer's messages. The customer has not seen the "
                "draft. Write the reply again using only facts from those sources."
            )
            # A rule note may already be the last message. Two system messages in a row are rejected.
            if self.messages and self.messages[-1]["role"] == "system":
                self.messages[-1]["content"] += "\n\n" + note
            else:
                self.messages.append({"role": "system", "content": note})

        # Limits: 8 calls and still no reply. Stop and send REPLY_STUCK, which offers a person.
        trace.append({"type": "error", "where": "loop", "error": "model call cap reached"})
        return done(REPLY_STUCK)

    # Handoff: once a teammate has joined (line 255), Claude is never called. The agent only
    # emails a record if asked and otherwise stays quiet: zero model calls, zero cost.
    def _paused(self, trace: list[dict], done, record: dict | None = None, zip_result: dict | None = None) -> TurnResult:
        """The model stays out once a handoff is waiting, and once a person has joined."""
        status = self.state.handoff.get("status")
        parts = []
        if zip_result is not None:
            parts.append(self._zip_reply(zip_result))
        if record and record.get("ok"):
            parts.append("I sent a written record to the email on your account.")
        reply = " ".join(parts)
        # An assistant turn has to follow the customer's message. The widget shows a waiting
        # line of its own, once, so this stays empty unless there is something new to say.
        quiet = reply or "(A teammate has this chat. Stay quiet.)"
        self.messages.append({"role": "assistant", "content": [{"type": "text", "text": quiet}]})
        trace.append({
            "type": "handoff",
            "status": status,
            "agent_name": self.state.handoff.get("agent_name"),
            "note": "A teammate has this chat, so the assistant stayed quiet." if status == "active"
            else "The chat is waiting for a teammate, so the assistant stayed quiet.",
        })
        trace.append({"type": "reply", "text": reply})
        return TurnResult(reply=reply, trace=trace, state=self.state.to_dict(), usage={
            "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "model_calls": 0,
        })

    # Leftover from the removed ZIP check: _maybe_zip returns None right away, so _zip_target,
    # _zip_reply and _with_zip never change anything. Safe to skip.
    def _zip_target(self, text: str) -> tuple[str, str] | None:
        explicit = _ZIP_FOR.search(text or "")
        if explicit:
            return explicit.group(1), explicit.group(2)
        found = _ZIP.search(text or "")
        if not found:
            return None
        if self.state.zip_challenge:
            return self.state.zip_challenge, found.group(1)
        if (
            re.fullmatch(r"\d{5}", (text or "").strip())
            and self.state.selected_order_id
            and self.state.selected_order_id not in self.state.postal_verified
        ):
            return self.state.selected_order_id, found.group(1)
        return None

    def _maybe_zip(self, text: str, trace: list[dict]) -> dict | None:
        # The ZIP step-up was removed. Address changes go through an emailed link instead.
        return None
        target = self._zip_target(text)
        if not target:
            return None
        if self.state.postal_locked:
            result = {"ok": False, "error": {"code": "POSTAL_LOCKED", "message": "Too many wrong ZIP codes."}}
            self._zip_line = self._zip_reply(result)
            return result
        result = self._invoke(
            "confirm_shipping_zip", {"order_id": target[0], "postal_code": target[1]}, trace
        )
        self._zip_line = self._zip_reply(result)
        return result

    def _zip_reply(self, result: dict) -> str:
        if result.get("postal_confirmed"):
            return "That ZIP matches the shipping address on this order."
        code = (result.get("error") or {}).get("code")
        if code == "POSTAL_LOCKED":
            return "That ZIP doesn't match, and there are no tries left in this chat."
        if code == "POSTAL_MISMATCH":
            left = max(policy.SETTINGS.postal_attempts - self.state.failed_postal, 0)
            noun = "try" if left == 1 else "tries"
            return f"That ZIP doesn't match the one on the order. {left} {noun} left."
        return "I couldn't check that ZIP."

    def _with_zip(self, reply: str) -> str:
        if not self._zip_line or self._zip_line in (reply or ""):
            return reply
        return f"{self._zip_line} {reply}".strip()

    def _automatic(self, text: str, trace: list[dict]) -> list[str]:
        """ZIP confirmation and the chat record are tools. Run them when the customer's message is the input."""
        notes = []
        zip_result = self._maybe_zip(text, trace)
        if zip_result is not None:
            notes.append("Shipping ZIP check (run by code from the ZIP they typed): " + json.dumps(zip_result))
        record = self._maybe_record(text, trace)
        if record is not None:
            notes.append("Conversation record (sent only to the email on the account): " + json.dumps(record))
        return notes

    # Privacy: code sends the emailed copy itself when a verified customer asks for one, once per chat.
    # It only ever goes to the email on the account.
    def _maybe_record(self, text: str, trace: list[dict]) -> dict | None:
        if (
            self.state.is_verified
            and _RECORD.search(text)
            and not any(m.get("type") == "conversation_record" for m in self.state.outbox)
        ):
            return self._invoke(
                "send_conversation_record",
                {"summary": "The customer asked for a written record of this chat."},
                trace,
            )
        return None

    # Handoff: runs escalation.evaluate with facts from the clipboard (the chosen order, open tickets,
    # the frustration count, delivered orders). Each rule fires once per chat and is logged for the panel.
    # Called before Claude (line 297) and again after every round of tools (line 351).
    def _sync_rules(self, text: str, trace: list[dict]) -> list[escalation.RuleHit]:
        created = {e["ticket_id"] for e in self.state.escalations}
        if escalation.NOT_RECEIVED.search(text or ""):
            self.state.not_received_turn = self.state.turn
        said_recently = (
            self.state.not_received_turn is not None and self.state.turn - self.state.not_received_turn <= 2
        )
        hits = escalation.evaluate(
            text,
            self.today,
            selected_order_id=self.state.selected_order_id,
            open_tickets=self.state.open_tickets,
            frustration_score=self.state.frustration_score,
            created_here=created,
            customer_name=self.state.customer_first_name,
            delivered_orders={o for o, s in self.state.order_status.items() if s == "delivered"},
            recently_said_not_received=said_recently,
        )
        known = {r["id"] for r in self.state.fired_rules}
        pending = {r["id"] for r in self.state.pending_rules}
        fresh = []
        for hit in hits:
            # A rule joins the pending list only when it first fires. The text is re-checked after every
            # tool call, so re-adding here would undo a tool that resolved it (an emailed address link).
            if hit.id in known:
                continue
            found = self._ticket_found(trace) if hit.id in ("broken_promise", "repeat_contact") else hit.found
            self.state.fired_rules.append({
                "id": hit.id, "why": hit.why, "sub": hit.sub, "found": found,
                "opened_on": hit.opened_on, "turn": self.state.turn,
            })
            trace.append({
                "type": "escalation_rule", "id": hit.id, "why": hit.why, "sub": hit.sub, "found": found,
            })
            fresh.append(hit)
            if hit.id not in pending and not self.state.handoff:
                self.state.pending_rules.append({"id": hit.id, "why": hit.why})
                pending.add(hit.id)
        return fresh

    def _rule_note(self, fresh: list[escalation.RuleHit]) -> str | None:
        if not fresh and not (self.state.pending_rules and not self.state.handoff):
            return None
        # Only nag about rules that just fired. Pending ones from earlier turns are still forced at the end.
        if not fresh:
            return None
        return escalation.instruction(fresh, self.state.is_verified)

    # Handoff: should code hand off right now? Yes if a rule is pending and Claude hasn't called
    # escalate_to_human. Most rules wait until the customer is verified; "asked for a person" and
    # "sustained frustration" don't need identity (escalation.NO_IDENTITY_NEEDED).
    def _needs_force(self, trace: list[dict]) -> bool:
        if self.state.handoff or not self.state.pending_rules:
            return False
        if any(e.get("type") == "tool_call" and e.get("name") == "escalate_to_human" and e.get("ok") for e in trace):
            return False
        ids = {r["id"] for r in self.state.pending_rules}
        if self.state.is_verified or self.state.verification_locked:
            return True
        return bool(ids & escalation.NO_IDENTITY_NEEDED)

    # Code calls the same escalate_to_human tool Claude would, through _invoke (line 709),
    # with the rule names as the reason.
    def _force_escalate(self, trace: list[dict], text: str) -> None:
        rules = "; ".join(r["id"] for r in self.state.pending_rules)
        self._invoke(
            "escalate_to_human",
            {
                "reason": rules or "escalation rule",
                "summary": f"Handed off because a rule fired ({rules}). The customer said: {text[:500]}",
            },
            trace,
        )

    def _ticket_found(self, trace: list[dict]) -> str:
        names = [e.get("name") for e in trace if e.get("type") == "tool_call" and e.get("ok")]
        who = f"{self.state.customer_first_name}'s" if self.state.customer_first_name else "the customer's"
        verified = "verify_customer" in names
        looked = any(name in names for name in ("get_order", "list_orders", "track_shipment"))
        if verified and not looked:
            return f"Found in {who} ticket history right after verification, before the order lookup."
        if looked:
            return f"Found in {who} ticket history. The order had already been looked up."
        return f"Found in {who} ticket history."

    def _choice_in(self, text: str) -> str | None:
        for choice, pattern in _CHOICE:
            if pattern.search(text or ""):
                return choice
        return None

    # Handoff: while waiting for a teammate, "refund", "replacement" or "carrier trace" in the
    # customer's message gets written onto the handoff by code, so the teammate sees it on arrival.
    def _maybe_note_choice(self, text: str, trace: list[dict]) -> dict | None:
        if not self.state.handoff or self.state.handoff.get("status") != "waiting":
            return None
        choice = self._choice_in(text)
        if not choice:
            return None
        if self.state.handoff.get("preference") == choice:
            return {"ok": True, "choice": choice, "already_noted": True}
        return self._invoke("note_handoff_choice", {"choice": choice}, trace)

    # Handoff: for a late or missing order, the handoff also offers a choice (replacement, refund or
    # carrier trace) for the teammate to carry out. These helpers decide when to add that offer.
    def _late_or_missed(self, trace: list[dict]) -> bool:
        if any(rule["id"] == "broken_promise" for rule in self.state.fired_rules):
            return True
        for event in trace:
            if event.get("type") != "tool_call" or not event.get("ok"):
                continue
            if event.get("name") not in ("get_order", "track_shipment"):
                continue
            result = event.get("result") or {}
            computed = ((result.get("order") or {}).get("computed") or result.get("computed") or {})
            if computed.get("significantly_late"):
                return True
        return False

    def _note_escalation(self, name: str, result: dict, trace: list[dict]) -> None:
        if name != "escalate_to_human" or not result.get("ok") or not self.state.handoff:
            return
        if self.state.handoff.get("offer_resolution"):
            return
        if self._late_or_missed(trace):
            self.state.handoff["offer_resolution"] = True

    def _resolution_offer(self) -> str:
        return (
            "While you wait, tell me what you'd like the teammate to do: ship a replacement, "
            "refund the order, or wait for the carrier trace. I can't do those myself; a teammate will. "
            "I can also email you a record of this chat."
        )

    def _with_resolution_offer(self, reply: str) -> str:
        handoff = self.state.handoff or {}
        if not handoff.get("offer_resolution") or handoff.get("offer_sent"):
            return reply
        low = (reply or "").lower()
        handoff["offer_sent"] = True
        if "replacement" in low and "refund" in low and ("trace" in low or "carrier" in low):
            return reply
        return f"{reply} {self._resolution_offer()}".strip()

    # The fixed line the customer sees when code forces a handoff.
    def _handoff_line(self) -> str:
        ticket = (self.state.handoff or {}).get("ticket_id")
        when = ""
        for rule in self.state.fired_rules:
            if rule["id"] != "broken_promise":
                continue
            opened = policy.parse_date(rule.get("opened_on"))
            if opened:
                month = (
                    "January", "February", "March", "April", "May", "June",
                    "July", "August", "September", "October", "November", "December",
                )[opened.month - 1]
                when = f" from {month} {opened.day}"
        ref = f" It's on {ticket}{when}." if ticket else ""
        return (
            "I'm bringing a teammate into this chat now. They can see the conversation, so you won't have to "
            f"repeat it.{ref} You can keep typing here."
        )

    # Panel: which IDs and amounts the reply reused from earlier turns instead of looking up again.
    def _from_context(self, reply: str) -> list[str]:
        """Order IDs and amounts in the reply that came from lookups in earlier turns, not this one:
        facts the assistant reused from the chat's context instead of fetching again."""
        start = getattr(self, "_turn_start", len(self._sources))
        docs = len(load_knowledge())
        earlier = "\n".join(self._sources[docs:start])
        now = "\n".join(self._sources[start:])
        ids = (grounding.extract_ids(reply) & grounding.extract_ids(earlier)) - grounding.extract_ids(now)
        cents = (grounding.extract_amounts(reply) & grounding.extract_amounts(earlier)) - grounding.extract_amounts(now)
        return sorted(ids) + [f"${c / 100:,.2f}" for c in sorted(cents)]

    # Tools that code runs by itself (forced handoff, emailed record, noting the handoff choice).
    # Same bouncer as Claude's requests (tools.run_tool), same fact-check pile, same panel entry.
    # Compare _run_tool right below (line 727).
    def _invoke(self, name: str, args: dict, trace: list[dict]) -> dict:
        first_call = len(self.api.calls)
        result = run_tool(self._ctx, name, args)
        self._sources.append(json.dumps(result, sort_keys=True)[: limits.MAX_TOOL_RESULT_CHARS])
        event = {
            "type": "tool_call", "name": name, "input": args, "ok": bool(result.get("ok")), "result": result,
            "api_calls": self.api.calls[first_call:],
        }
        reads = policy.reads_for_tool(name)
        if reads:
            event["policy"] = reads
        trace.append(event)
        self._note_escalation(name, result, trace)
        return result

    # ---- One tool request from Claude --------------------------------------------
    # Called from the loop at line 345 with one request slip (tool_use: .name, .input, .id).
    # Hands back one answer slip (tool_result), which goes back to line 345 and into the transcript.
    def _run_tool(self, tool_use: Any, trace: list[dict]) -> dict:
        args = tool_use.input if isinstance(tool_use.input, dict) else {}
        first_call = len(self.api.calls)
        # Cost: the key is the tool name plus its inputs, like get_order + {"order_id": "BK-1001"}.
        key = tool_use.name + json.dumps(args, sort_keys=True)
        # Never during a handoff: the tool layer refuses lookups then, and the reuse must not get around that.
        reused = tool_use.name in _CONTEXT_TOOLS and key in self._context_results and not self.state.handoff
        if reused:
            # Already looked up in this chat and nothing has changed since: answer from context, no system call.
            result = self._context_results[key]
            if args.get("order_id"):
                self.state.selected_order_id = normalize_order_id(args["order_id"])
        else:
            try:
                # Not seen before: hand it to the bouncer in tools.py (run_tool, line 1226). It checks
                # the tool exists, the inputs, a handoff in progress and verification, then runs the handler.
                result = run_tool(self._ctx, tool_use.name, args)
            except Exception as e:  # a bug in a handler must not take the conversation down
                result = {"ok": False, "error": {"code": "TOOL_FAILED", "message": "That lookup failed. Try once more or hand off to a person."}}
                trace.append({"type": "error", "where": tool_use.name, "error": type(e).__name__})
            # Save successful lookups. A confirmed change wipes them, so nothing stale is ever reused.
            if tool_use.name in _CONTEXT_TOOLS and result.get("ok"):
                self._context_results[key] = result
            elif tool_use.name in _CHANGES_DATA and result.get("ok"):
                self._context_results.clear()
        # Turn the result into text Claude can read (size-capped) and add it to the fact-check pile, so
        # its IDs and amounts count as real.
        payload = json.dumps(result, sort_keys=True)[: limits.MAX_TOOL_RESULT_CHARS]
        self._sources.append(payload)
        ok = bool(result.get("ok"))
        # Panel: one entry per tool call, with the API requests it made and the policy.toml values its
        # code read (policy.reads_for_tool). Claude never reads policy.toml itself.
        event = {
            "type": "tool_call", "name": tool_use.name, "input": args, "ok": ok, "result": result,
            # The HTTP requests this tool made to the Bookly API, for the under-the-hood view.
            "api_calls": self.api.calls[first_call:],
        }
        if reused:
            event["from_context"] = True
        reads = policy.reads_for_tool(tool_use.name)
        if reads:
            event["policy"] = reads
        trace.append(event)
        # Handoff: if this was a handoff on a late or missing order, remember to offer the choices.
        self._note_escalation(tool_use.name, result, trace)
        # The answer slip. tool_use_id matches Claude's request, and is_error tells Claude it failed so it
        # can recover in words. This goes back to line 345.
        block = {"type": "tool_result", "tool_use_id": tool_use.id, "content": payload}
        if not ok:
            block["is_error"] = True
        return block


# Cost: token counts per call, including cache reads and writes, shown in the panel.
def _usage_dict(response: Any) -> dict:
    u = response.usage
    return {
        "input": getattr(u, "input_tokens", 0) or 0,
        "output": getattr(u, "output_tokens", 0) or 0,
        "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
        "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
    }


def _add_usage(total: dict, response: Any) -> None:
    for k, v in _usage_dict(response).items():
        total[k] += v
    total["model_calls"] += 1



# Panel: every trace.append in this file also streams to the web page as it happens (web/app.py).
class _LiveTrace(list):
    """A trace list that also reports each event as it's added. A failing listener never breaks a turn."""

    def __init__(self, listener: Callable[[dict], None] | None):
        super().__init__()
        self._listener = listener

    def append(self, event: dict) -> None:
        super().append(event)
        if self._listener:
            try:
                self._listener(event)
            except Exception:
                pass
