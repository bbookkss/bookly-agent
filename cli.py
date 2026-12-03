"""Chat with the Bookly agent in the terminal.

    uv run python cli.py            # just the conversation
    uv run python cli.py --trace    # also show tool calls, guardrail refusals and token usage

Type 'quit' to exit. Each run starts with fresh demo data.
"""

from __future__ import annotations

import argparse
import json


DIM, BOLD, RED, GREEN, RESET = "\033[2m", "\033[1m", "\033[31m", "\033[32m", "\033[0m"


def show_trace(result) -> None:
    for e in result.trace:
        if e["type"] == "tool_call":
            mark = f"{GREEN}ok{RESET}" if e["ok"] else f"{RED}{e['result']['error']['code']}{RESET}"
            print(f"{DIM}  · {e['name']}({json.dumps(e['input'])}) → {RESET}{mark}")
            for c in e.get("api_calls", []):
                print(f"{DIM}      {c['method']} {c['path']} → {c['status']} ({c['ms']} ms){RESET}")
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

    from bookly import config

    config.load_dotenv()
    from bookly.agent import Agent

    agent = Agent()
    data = "Supabase" if config.database_url() else "local data"
    print(f"{BOLD}Bookly support{RESET} {DIM}(model {agent.model}, {data}, today {agent.today}, 'quit' to exit){RESET}\n")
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
