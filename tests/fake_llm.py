"""A scripted stand-in for Claude, so the agent loop can be tested without API calls or cost.

Each scripted response is what Claude "says" on the next model call. Every request is checked against
the Messages API's structural rules first, so a malformed history fails the test the way the real API
would reject it.
"""

from __future__ import annotations

import copy
import itertools
from types import SimpleNamespace

_ids = itertools.count(1)


def text(t: str, stop_reason: str = "end_turn") -> SimpleNamespace:
    return _response([SimpleNamespace(type="text", text=t)], stop_reason)


def tools(*calls: tuple[str, dict], preamble: str | None = None) -> SimpleNamespace:
    blocks = [SimpleNamespace(type="text", text=preamble)] if preamble else []
    blocks += [SimpleNamespace(type="tool_use", id=f"toolu_{next(_ids)}", name=n, input=i) for n, i in calls]
    return _response(blocks, "tool_use")


def refusal() -> SimpleNamespace:
    return _response([], "refusal")


def _response(content, stop_reason, usage=None):
    u = usage or {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 0}
    return SimpleNamespace(content=content, stop_reason=stop_reason, usage=SimpleNamespace(**u))


class FakeLLM:
    def __init__(self, script: list):
        self.script = list(script)
        self.requests: list[dict] = []

    def create(self, **kwargs):
        validate(kwargs["messages"])
        self.requests.append(copy.deepcopy(kwargs))
        if not self.script:
            raise AssertionError("FakeLLM ran out of scripted responses")
        nxt = self.script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _blocks(msg):
    c = msg["content"]
    return [{"type": "text", "text": c}] if isinstance(c, str) else c


def _get(block, key):
    return block[key] if isinstance(block, dict) else getattr(block, key)


def validate(messages: list[dict]) -> None:
    """The rules the real API enforces that a hand-written loop can most easily break."""
    assert messages, "messages must not be empty"
    assert messages[0]["role"] == "user", "first message must be from the user"
    for i, msg in enumerate(messages):
        role = msg["role"]
        assert role in ("user", "assistant", "system"), role
        if i > 0:
            assert (role, messages[i - 1]["role"]) not in {("user", "user"), ("assistant", "assistant")}, (
                f"two {role} messages in a row at {i}"
            )
        if role == "system":
            assert messages[i - 1]["role"] == "user", "system message must follow a user message"
            assert i == len(messages) - 1 or messages[i + 1]["role"] == "assistant", (
                "system message must be last or followed by an assistant message"
            )
        if role == "assistant":
            uses = [_get(b, "id") for b in _blocks(msg) if _get(b, "type") == "tool_use"]
            if uses:
                assert i + 1 < len(messages), "tool_use with no tool_result after it"
                results = {_get(b, "tool_use_id") for b in _blocks(messages[i + 1]) if _get(b, "type") == "tool_result"}
                assert set(uses) <= results, f"tool_use ids {set(uses) - results} have no tool_result"
