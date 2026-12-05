"""The demo console: a customer chat on the left, what the agent is doing on the right.

    uv run uvicorn bookly.web.main:app --port 8000     # then open http://localhost:8000
                                                       # the Bookly API's docs are at /api/docs

One process serves three things:
  /          the demo page (static HTML)
  /chat/...  the agent: one Agent per browser chat, kept in memory
  /api/...   the Bookly API (the same app the tools call)
"""

from __future__ import annotations

import hmac
import json
import queue
import os
import re
import secrets
import threading
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path

DOCS = Path(__file__).resolve().parents[2] / "docs"

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from bookly import config, policy
from bookly.web import progress
from bookly.api import create_app
from bookly.backend import make_backend
from bookly.client import BooklyClient
from bookly.errors import ApiError

STATIC = Path(__file__).parent / "static"
MAX_CHATS = 200  # oldest chats are dropped beyond this


class Message(BaseModel):
    text: str


class Join(BaseModel):
    name: str


class HumanReply(BaseModel):
    text: str


class Chat:
    def __init__(self, backend, llm_factory=None):
        from bookly.agent import Agent

        self.api = BooklyClient.in_process(backend)
        self.agent = Agent(api=self.api, **({"llm": llm_factory()} if llm_factory else {}))
        self.lock = threading.Lock()  # one message at a time per chat
        self.totals = {"model_calls": 0, "input": 0, "cache_read": 0, "cache_write": 0, "output": 0}
        self.history: list[dict] = []  # every turn, so the console can replay a chat started in the widget
        self.settings: dict = {}


def _has_api_key() -> bool:
    """A real-looking key, not empty and not the placeholder from an old .env.example."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    return key.startswith("sk-") and key not in {"sk-ant-...", "sk-ant-"}


def _settings() -> dict:
    s = policy.SETTINGS
    return {
        "return_window_days": s.return_window_days,
        "non_returnable_formats": sorted(s.non_returnable_formats),
        "late_threshold_business_days": s.late_threshold_business_days,
        "return_refund_timeline": s.return_refund_timeline,
        "cancel_refund_timeline": s.cancel_refund_timeline,
        "promotion": f"{s.promo_code}: {s.promo_percent_off}% off, orders {s.promo_starts_on:%b} {s.promo_starts_on.day} to "
                     f"{s.promo_ends_on:%b} {s.promo_ends_on.day}, min {policy.money(s.promo_minimum_order_cents).removesuffix('.00')}",
        "support_email": s.support_email,
        "follow_up_sla_business_days": s.follow_up_sla_business_days,
        "verify_attempts": s.verify_attempts,
        "postal_attempts": s.postal_attempts,
    }


def _orders(chat: Chat) -> list[dict]:
    """The verified customer's orders straight from the API, with what policy says about each."""
    from bookly.tools import _load_order

    state = chat.agent.state
    if state.verified_customer_id:
        ids = [o["order_id"] for o in chat.api.list_orders(state.verified_customer_id)]
    elif state.verified_guest_order:
        ids = [state.verified_guest_order]
    else:
        return []
    today = chat.agent.today
    rows = []
    for oid in ids:
        o = _load_order(chat.agent._ctx, oid)
        checks = policy.check_return_eligibility(o, [], today)
        if policy.check_cancellation(o).cancellable:
            note = "can cancel"
        elif o["status"] == "delivered":
            eligible = sum(c.eligible for c in checks)
            returned = sum(1 for i in o["items"] if i.get("return_id"))
            parts = [f"{eligible} of {len(checks)} returnable"]
            if returned:
                parts.append(f"{returned} returned")
            note = " · ".join(parts)
        elif policy.is_significantly_late(o, today):
            note = f"{policy.business_days_late(o, today)} business days late"
        else:
            note = o["status"]
        rows.append({
            "order_id": oid,
            "status": o["status"],
            "placed_at": o["placed_at"],
            "delivered_at": o["delivered_at"],
            "items": len(o["items"]),
            "total": policy.money(policy.order_total_cents(o)),
            "note": note,
            "selected": oid == state.selected_order_id,
        })
    return rows


def _outcome(state) -> str:
    if state.handoff and state.handoff.get("status") == "active":
        return "With a teammate"
    if state.escalations:
        return "Handed off"
    if any(p.status == "pending" for p in state.proposals.values()):
        return "Waiting on customer"
    if state.completed_actions:
        return "Resolved"
    return "In progress"


def _snapshot(chat: Chat, with_orders: bool = True) -> dict:
    state = chat.agent.state
    return {
        "state": {
            "verified_email": state.verified_email,
            "customer_id": state.verified_customer_id,
            "guest_order": state.verified_guest_order,
            "selected_order_id": state.selected_order_id,
            "failed_verifications": state.failed_verifications,
            "eligible": {
                oid: [sku for sku, r in items.items() if r["eligible"]] for oid, items in state.eligibility.items()
            },
            "proposals": [asdict(p) for p in state.proposals.values()],
            "completed_actions": state.completed_actions,
            "escalations": state.escalations,
            "outbox": state.outbox,
            "fired_rules": state.fired_rules,
            "handoff": state.handoff,
            "zip_challenge": state.zip_challenge,
            "postal_verified": state.postal_verified,
            "postal_locked": state.postal_locked,
            "frustration_score": state.frustration_score,
        },
        "outcome": _outcome(state),
        "orders": _orders(chat) if with_orders else [],
        "totals": chat.totals,
        "history_length": len(chat.history),
    }


# --- the app ------------------------------------------------------------------


def create_web_app(backend=None, llm_factory=None, passcode: str | None = None) -> FastAPI:
    """backend and llm_factory are injectable so tests run without Supabase or the real model."""
    backend = backend or make_backend()
    app = FastAPI(title="Bookly demo", docs_url=None, redoc_url=None)
    app.mount("/api", create_app(backend, api_key=config.api_key()))
    chats: OrderedDict[str, Chat] = OrderedDict()
    lock = threading.Lock()

    def _check(given: str | None) -> None:
        if passcode and not hmac.compare_digest(given or "", passcode):
            raise HTTPException(401, "Wrong or missing passcode.")

    def _resolve(chat_id: str) -> str:
        """'latest' means the newest chat waiting for or with a teammate, else the newest chat.
        It lets a teammate open /console?chat=latest without the storefront linking to the console."""
        if chat_id != "latest":
            return chat_id
        with lock:
            ids = list(chats)
            handed = [i for i in ids if chats[i].agent.state.handoff]
        if not (handed or ids):
            raise HTTPException(404, "No chats yet.")
        return (handed or ids)[-1]

    def _chat(chat_id: str) -> Chat:
        with lock:
            chat = chats.get(chat_id)
        if chat is None:
            raise HTTPException(404, "This chat has expired. Start a new one.")
        return chat



    @app.get("/")
    def storefront():
        """The Bookly homepage, with the support widget in the corner."""
        return FileResponse(STATIC / "store.html")

    @app.get("/console")
    def console():
        """The same agent with everything visible: tool calls, API requests, guardrails, state."""
        return FileResponse(STATIC / "console.html")

    @app.get("/policies")
    def policies_page():
        """A readable view of everything the assistant reads: policy docs, procedures, policy.toml."""
        return FileResponse(STATIC / "policies.html")

    @app.get("/policies/data")
    def policies_data():
        """The files behind /policies. Knowledge docs are shown with policy.toml's values filled in,
        exactly as the assistant receives them."""
        from bookly.knowledge import all_knowledge, load_procedures

        def md_files(docs, folder):
            return [{"id": f"{folder}/{d.name}", "title": d.title, "path": f"bookly/{folder}/{d.name}.md",
                     "kind": "md", "text": d.text} for d in docs]

        return {"groups": [
            {
                "id": "knowledge",
                "title": "What the assistant knows",
                "why": "Bookly's customer-facing policy, one file per topic, so the support team can change "
                       "returns without touching shipping. All of them are given to the assistant in full on "
                       "every turn; nothing is searched. Its answers about policy come from these words.",
                "files": md_files(all_knowledge(), "knowledge"),
            },
            {
                "id": "procedures",
                "title": "How the assistant works",
                "why": "Step-by-step playbooks for each kind of request. They're kept apart from the policy, so "
                       "how we help can change without changing what the policy says.",
                "files": md_files(load_procedures(), "procedures"),
            },
            {
                "id": "rules",
                "title": "Numbers code enforces",
                "why": "The return window, refund timelines and when a person steps in. Code enforces these, "
                       "and the policy docs show the same values, so what the assistant says and what the "
                       "system does can't drift apart.",
                "files": [{"id": "rules/policy", "title": "policy.toml", "path": "bookly/policy.toml",
                           "kind": "toml", "text": policy.POLICY_PATH.read_text()}],
            },
        ]}

    @app.get("/docs/{name}")
    def doc(name: str):
        """The design notes, so the storefront panel can link to them."""
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.md", name):
            raise HTTPException(404, "No such note.")
        path = DOCS / name
        if not path.is_file():
            raise HTTPException(404, "No such note.")
        return FileResponse(path, media_type="text/plain; charset=utf-8")


    @app.get("/config")
    def get_config():
        return {
            "model": config.model_name(),
            "today": config.today().isoformat(),
            "data": "Supabase" if config.database_url() else "local data",
            "passcode_required": passcode is not None,
        "api_key_set": _has_api_key() or llm_factory is not None,
        "promotion": {
            "code": policy.SETTINGS.promo_code,
            "percent_off": policy.SETTINGS.promo_percent_off,
            "ends_on": policy.SETTINGS.promo_ends_on.isoformat(),
            "minimum": policy.money(policy.SETTINGS.promo_minimum_order_cents).removesuffix(".00"),
        },
        }


    @app.post("/chat")
    def new_chat(x_demo_passcode: str | None = Header(default=None)):
        """Start a conversation. Re-reads policy.toml and the knowledge docs, so CX edits apply now."""
        _check(x_demo_passcode)
        if llm_factory is None and not _has_api_key():
            raise HTTPException(503, "No ANTHROPIC_API_KEY set. Add it to .env and restart the server.")
        try:
            policy.reload_settings()
        except policy.PolicyConfigError as e:
            raise HTTPException(422, f"policy.toml was not applied: {e}")
        chat_id = secrets.token_urlsafe(12)
        chat = Chat(backend, llm_factory)
        chat.settings = _settings()
        with lock:
            chats[chat_id] = chat
            while len(chats) > MAX_CHATS:
                chats.popitem(last=False)
        return {"chat_id": chat_id, "settings": _settings(), **_snapshot(chat)}


    @app.post("/chat/{chat_id}/message")
    def send(chat_id: str, body: Message, x_demo_passcode: str | None = Header(default=None)):
        _check(x_demo_passcode)
        chat = _chat(chat_id)
        with chat.lock:
            result = chat.agent.respond(body.text)
            for k in chat.totals:
                chat.totals[k] += result.usage.get(k, 0)
            turn = {"text": body.text, "reply": result.reply, "trace": result.trace, "usage": result.usage}
            chat.history.append(turn)
            return {**turn, **_snapshot(chat)}

    @app.post("/chat/{chat_id}/stream")
    def send_streaming(chat_id: str, body: Message, x_demo_passcode: str | None = Header(default=None)):
        """Same as /message, but streams one-line status updates while the agent works (NDJSON),
        then the full result as the last line."""
        _check(x_demo_passcode)
        chat = _chat(chat_id)
        events: queue.Queue = queue.Queue()

        def work() -> None:
            with chat.lock:
                def on_event(e: dict) -> None:
                    events.put({"type": "trace", "event": e})
                    label = progress.label(e)
                    if label:
                        events.put({"type": "status", "label": label})

                chat.agent.on_event = on_event
                try:
                    result = chat.agent.respond(body.text)
                    for k in chat.totals:
                        chat.totals[k] += result.usage.get(k, 0)
                    turn = {"text": body.text, "reply": result.reply, "trace": result.trace, "usage": result.usage}
                    chat.history.append(turn)
                    events.put({"type": "done", **turn, **_snapshot(chat)})
                except Exception as e:  # report instead of leaving the browser waiting
                    events.put({"type": "error", "detail": f"{type(e).__name__}"})
                finally:
                    chat.agent.on_event = None

        threading.Thread(target=work, daemon=True).start()

        def stream():
            while True:
                event = events.get()
                yield json.dumps(event, default=str) + "\n"
                if event["type"] in ("done", "error"):
                    return

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    @app.post("/chat/{chat_id}/join")
    def join(chat_id: str, body: Join, x_demo_passcode: str | None = Header(default=None)):
        """A CX person takes the chat the agent handed off. They join the same conversation."""
        _check(x_demo_passcode)
        chat = _chat(chat_id)
        name = body.name.strip() or "Bookly support"
        with chat.lock:
            handoff = chat.agent.state.handoff
            if not handoff or handoff.get("status") not in ("waiting", "active"):
                raise HTTPException(409, "This chat hasn't been handed off.")
            handoff["status"] = "active"
            handoff["agent_name"] = name
            line = f"{name} from Bookly joined the chat"
            chat.history.append({"kind": "join", "text": line, "agent_name": name})
            return {"ok": True, "history": chat.history, **_snapshot(chat)}

    @app.post("/chat/{chat_id}/human-reply")
    def human_reply(chat_id: str, body: HumanReply, x_demo_passcode: str | None = Header(default=None)):
        """A reply from the person who joined. The assistant stays quiet while they have the chat."""
        _check(x_demo_passcode)
        chat = _chat(chat_id)
        text = body.text.strip()
        if not text:
            raise HTTPException(422, "Write a reply.")
        with chat.lock:
            if not chat.agent.state.human_has_chat:
                raise HTTPException(409, "Join the chat first.")
            chat.history.append({
                "kind": "human",
                "text": text,
                "agent_name": chat.agent.state.handoff.get("agent_name"),
            })
            return {"ok": True, "history": chat.history, **_snapshot(chat)}

    @app.get("/chat/{chat_id}")
    def chat_history(chat_id: str, light: bool = False, x_demo_passcode: str | None = Header(default=None)):
        """Everything so far in one chat, for opening a widget conversation in the console.
        light=1 skips the order lookups: the storefront's handoff poll only needs history and state."""
        _check(x_demo_passcode)
        chat_id = _resolve(chat_id)
        chat = _chat(chat_id)
        with chat.lock:
            snap = _snapshot(chat, with_orders=not light)
            return {"chat_id": chat_id, "settings": chat.settings, "history": chat.history, **snap}


    @app.post("/reset-data")
    def reset_data(x_demo_passcode: str | None = Header(default=None)):
        """Put every system back to the seed data (undoes returns, cancellations, tickets)."""
        _check(x_demo_passcode)
        try:
            backend.reset()
        except ApiError as e:
            raise HTTPException(500, e.message)
        return {"ok": True}

    return app
