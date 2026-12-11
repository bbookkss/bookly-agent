"""Every limit on the agent in one place, each overridable by an env var (same idea as Circles' limits.ts).

They protect the bill and keep one runaway conversation from looping forever. When the demo is hosted,
a flood can be answered by tightening a number in the host's settings without a code change.
"""

from __future__ import annotations

import os


def _int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        return default
    return value if value > 0 else default


# Model calls allowed inside one customer turn (each round of tool use is one call).
# Enforced in agent.py: the loop cap (line 313), and the message and chat limits (line 235).
MAX_MODEL_CALLS_PER_TURN = _int("BOOKLY_MAX_MODEL_CALLS", 8)
# Output cap per model call, including thinking. Generous so replies never cut off mid-sentence.
MAX_TOKENS = _int("BOOKLY_MAX_TOKENS", 16000)
# Customer messages per conversation, and characters per message.
MAX_TURNS_PER_CONVERSATION = _int("BOOKLY_MAX_TURNS", 30)
MAX_MESSAGE_CHARS = _int("BOOKLY_MAX_MESSAGE_CHARS", 2000)
# Characters of one tool result sent back to the model.
MAX_TOOL_RESULT_CHARS = _int("BOOKLY_MAX_TOOL_RESULT_CHARS", 12000)
