"""Chat with the Bookly agent in the terminal.

    uv run python cli.py            # just the conversation
    uv run python cli.py --trace    # also show tool calls, guardrail refusals and token usage

Type 'quit' to exit. Each run starts with fresh demo data.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def load_dotenv(path: Path = Path(__file__).parent / ".env") -> None:
    """Minimal .env reader so there's no extra dependency. Real env vars win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


DIM, BOLD, RED, GREEN, RESET = "\033[2m", "\033[1m", "\033[31m", "\033[32m", "\033[0m"


def show_trace(result) -> None:
    for e in result.trace:
        if e["type"] == "tool_call":
            mark = f"{GREEN}ok{RESET}" if e["ok"] else f"{RED}{e['result']['error']['code']}{RESET}"
            print(f"{DIM}  · {e['name']}({json.dumps(e['input'])}) → {RESET}{mark}")
        elif e["type"] == "grounding" and not e["ok"]:
            print(f"{RED}  · grounding check flagged {e['unsupported']}, asked for a revision{RESET}")
        elif e["type"] == "error":
            print(f"{RED}  · error in {e['where']}: {e['error']}{RESET}")
    u = result.usage
    print(f"{DIM}  · {u['model_calls']} model call(s), tokens in {u['input']} / cached {u['cache_read']} / "
          f"cache write {u['cache_write']} / out {u['output']}{RESET}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat with the Bookly support agent.")
    parser.add_argument("--trace", action="store_true", help="show tool calls and usage after each reply")
    args = parser.parse_args()

    load_dotenv()
    from bookly import config
    from bookly.agent import Agent

    agent = Agent()
    print(f"{BOLD}Bookly support{RESET} {DIM}(model {agent.model}, today {agent.today}, 'quit' to exit){RESET}\n")
    while True:
        try:
            text = input(f"{BOLD}you ›{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in {"quit", "exit"}:
            break
        if not text:
            continue
        result = agent.respond(text)
        if args.trace:
            show_trace(result)
        print(f"{BOLD}bookly ›{RESET} {result.reply}\n")


if __name__ == "__main__":
    main()
