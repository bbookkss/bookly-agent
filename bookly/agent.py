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

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Protocol

import anthropic

from bookly import config, grounding, limits
from bookly.knowledge import load_knowledge
from bookly.prompt import build_system_prompt
from bookly.state import ConversationState
from bookly.client import BooklyClient
from bookly.tools import TOOL_SCHEMAS, ToolContext, run_tool

# Models that accept the server-side refusal fallback. Others get the plain request.
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

REPLY_REFUSED = "Sorry, I can't help with that one. Is there something about an order or Bookly's policies I can help with?"
REPLY_STUCK = "Sorry, I wasn't able to finish that. Could you try asking again, or I can hand you to a person on the team."
REPLY_UNVERIFIED = "Sorry, I couldn't double-check the details in my answer. Could you ask again, or I can hand you to a person on the team."
REPLY_API_ERROR = "Sorry, I'm having trouble connecting right now. Please try again in a moment."
REPLY_TOO_LONG = "That message is a bit long for me. Could you shorten it?"
REPLY_CONVERSATION_LIMIT = "This conversation has reached its length limit. Please start a new chat to continue."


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


@dataclass
class Agent:
    llm: LLM = field(default_factory=AnthropicLLM)
    api: BooklyClient = field(default_factory=BooklyClient.from_env)
    state: ConversationState = field(default_factory=ConversationState)
    today: date = field(default_factory=config.today)
    model: str = field(default_factory=config.model_name)
    effort: str = field(default_factory=config.effort)
    messages: list[dict] = field(default_factory=list)
    # Everything the agent may quote facts from: tool results, knowledge base, customer text.
    _sources: list[str] = field(default_factory=list)
    # Called with each trace event as it happens (the web widget streams these as progress).
    on_event: Callable[[dict], None] | None = None

    def __post_init__(self) -> None:
        self.system_prompt = build_system_prompt(self.today)
        self._sources.extend(d.text for d in load_knowledge())
        self._tools = [{**schema, "strict": True} for schema in TOOL_SCHEMAS]
        self._ctx = ToolContext(api=self.api, state=self.state, today=self.today)

    # -- request -------------------------------------------------------------------

    def _request(self, messages: list[dict]) -> dict:
        req: dict[str, Any] = {
            "model": self.model,
            "max_tokens": limits.MAX_TOKENS,
            # Tools come first in the cache prefix, then this block: both are cached together.
            "system": [{"type": "text", "text": self.system_prompt, "cache_control": {"type": "ephemeral"}}],
            "tools": self._tools,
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

    def respond(self, customer_text: str) -> TurnResult:
        trace: list[dict] = _LiveTrace(self.on_event)
        usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "model_calls": 0}

        def done(reply: str) -> TurnResult:
            # A system message must be followed by an assistant turn. If the turn ended right after one
            # (a revision that failed or errored), record what the customer was actually sent.
            if self.messages and self.messages[-1]["role"] == "system":
                self.messages.append({"role": "assistant", "content": [{"type": "text", "text": reply}]})
            trace.append({"type": "reply", "text": reply})
            return TurnResult(reply=reply, trace=trace, state=self.state.to_dict(), usage=usage)

        text = (customer_text or "").strip()
        if len(text) > limits.MAX_MESSAGE_CHARS:
            return done(REPLY_TOO_LONG)
        if self.state.turn >= limits.MAX_TURNS_PER_CONVERSATION:
            return done(REPLY_CONVERSATION_LIMIT)

        turn = self.state.begin_turn()
        trace.append({"type": "turn", "turn": turn, "customer": text})
        self._append_user([{"type": "text", "text": text}])
        self._sources.append(text)

        revised = False
        for call_no in range(1, limits.MAX_MODEL_CALLS_PER_TURN + 1):
            try:
                response = self.llm.create(**self._request(self.messages))
            except anthropic.APIError as e:
                trace.append({"type": "error", "where": "model_call", "error": type(e).__name__})
                return done(REPLY_API_ERROR)

            _add_usage(usage, response)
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

            if response.stop_reason == "refusal":
                # Nothing appended: the refused response never enters history.
                return done(REPLY_REFUSED)

            if response.stop_reason == "tool_use" and tool_uses:
                self.messages.append({"role": "assistant", "content": response.content})
                results = [self._run_tool(t, trace) for t in tool_uses]
                # All results go back in ONE user message, so Claude keeps making parallel calls.
                self.messages.append({"role": "user", "content": results})
                continue

            if response.stop_reason == "max_tokens" or not said:
                # Not appended: a cut-off response can hold a half-written tool call with no result.
                trace.append({"type": "error", "where": "model_call", "error": f"no usable reply ({response.stop_reason})"})
                return done(REPLY_STUCK)

            # A text reply. Check it before the customer sees it.
            check = grounding.check(said, self._sources)
            trace.append({"type": "grounding", **check.to_dict(), "revision": revised})
            if check.ok:
                self.messages.append({"role": "assistant", "content": response.content})
                return done(said)
            if revised:
                # Already revised once and still unsupported: don't send numbers we can't back up.
                # The draft is dropped; done() records the fallback the customer actually saw.
                return done(REPLY_UNVERIFIED)

            # Drop the draft (never shown, never stored) and ask for a revision. The note goes in as a
            # mid-conversation system message: operator authority, and it doesn't touch the cached prefix.
            revised = True
            self.messages.append({
                "role": "system",
                "content": (
                    f"Automated check: your draft reply mentioned {check.describe()}, which does not appear in any "
                    "tool result, the knowledge base, or the customer's messages. The customer has not seen the "
                    "draft. Write the reply again using only facts from those sources."
                ),
            })

        trace.append({"type": "error", "where": "loop", "error": "model call cap reached"})
        return done(REPLY_STUCK)

    def _run_tool(self, tool_use: Any, trace: list[dict]) -> dict:
        args = tool_use.input if isinstance(tool_use.input, dict) else {}
        first_call = len(self.api.calls)
        try:
            result = run_tool(self._ctx, tool_use.name, args)
        except Exception as e:  # a bug in a handler must not take the conversation down
            result = {"ok": False, "error": {"code": "TOOL_FAILED", "message": "That lookup failed. Try once more or hand off to a person."}}
            trace.append({"type": "error", "where": tool_use.name, "error": type(e).__name__})
        payload = json.dumps(result, sort_keys=True)[: limits.MAX_TOOL_RESULT_CHARS]
        self._sources.append(payload)
        ok = bool(result.get("ok"))
        trace.append({
            "type": "tool_call", "name": tool_use.name, "input": args, "ok": ok, "result": result,
            # The HTTP requests this tool made to the Bookly API, for the under-the-hood view.
            "api_calls": self.api.calls[first_call:],
        })
        block = {"type": "tool_result", "tool_use_id": tool_use.id, "content": payload}
        if not ok:
            block["is_error"] = True
        return block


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
