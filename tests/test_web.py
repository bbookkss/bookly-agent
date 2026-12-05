"""The demo console's server, end to end with a scripted fake Claude. No API key, no Supabase."""

from fastapi.testclient import TestClient

from bookly.backend.local import LocalBackend
from bookly.web.app import create_web_app
from tests import fake_llm as F
from tests.conftest import BEN


def web(script, passcode=None):
    backend = LocalBackend.from_seed()
    app = create_web_app(backend=backend, llm_factory=lambda: F.FakeLLM(list(script)), passcode=passcode)
    return TestClient(app), backend


def test_page_and_api_docs_are_served():
    client, _ = web([])
    page = client.get("/").text
    assert "Bookly Help" in page             # the storefront with the widget
    assert '<button id="hood-link"' in page  # the menu opens the side panel
    assert "loaded in full" in page and "/docs/DECISIONS.md" in page
    assert 'placeholder="5-digit ZIP"' in page
    assert "Ship a replacement" in page and "note_handoff_choice" in page
    assert "Waiting for a Bookly teammate to join" in page
    assert "data-turn" in page and "renderedUpTo" in page
    assert 'placeholder="80302"' not in page
    assert "Bookly Demo Console" in client.get("/console").text
    assert client.get("/api/openapi.json").json()["info"]["title"] == "Bookly API"
    assert client.get("/config").json()["data"] == "local data"
    notes = client.get("/docs/DECISIONS.md")
    assert notes.status_code == 200 and "text/plain" in notes.headers["content-type"]


def test_full_return_through_the_web_endpoints():
    client, backend = web([
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1002"})),
        F.tools(("check_return_eligibility", {"order_id": "BK-1002", "skus": []})),
        F.tools(("propose_action", {"action": "return", "order_id": "BK-1002", "skus": ["HC-SAS-02"], "reason": "dupe"})),
        F.tools(("confirm_action", {"proposal_id": "P-1"})),  # too early: blocked
        F.text("Return Salt and Signal for $28.00. Shall I go ahead?"),
        F.tools(("confirm_action", {"proposal_id": "P-1"})),
        F.text("Done. Your return number is RMA-1002-1."),
    ])
    chat = client.post("/chat").json()
    assert chat["settings"]["return_window_days"] == 30 and chat["orders"] == []

    r1 = client.post(f"/chat/{chat['chat_id']}/message", json={"text": "return Salt and Signal, ben.bookstaver@example.com BK-1002"}).json()
    blocked = [e for e in r1["trace"] if e["type"] == "tool_call" and not e["ok"]]
    assert blocked[0]["result"]["error"]["code"] == "AWAITING_CUSTOMER_CONFIRMATION"
    assert r1["outcome"] == "Waiting on customer"
    assert [o["order_id"] for o in r1["orders"]] == ["BK-1004", "BK-1001", "BK-1002", "BK-1003"]
    assert next(o for o in r1["orders"] if o["order_id"] == "BK-1002")["selected"] is True

    r2 = client.post(f"/chat/{chat['chat_id']}/message", json={"text": "Yes, go ahead"}).json()
    assert r2["reply"] == "Done. Your return number is RMA-1002-1."
    assert r2["outcome"] == "Resolved" and r2["totals"]["model_calls"] == 7
    assert backend.list_returns("BK-1002")[0]["return_id"] == "RMA-1002-1"

    # The console can replay a chat that started in the storefront widget.
    h = client.get(f"/chat/{chat['chat_id']}").json()
    assert [t["text"] for t in h["history"]] == ["return Salt and Signal, ben.bookstaver@example.com BK-1002", "Yes, go ahead"]
    assert h["settings"]["return_window_days"] == 30 and h["outcome"] == "Resolved"

    # Reset puts the data back.
    assert client.post("/reset-data").json() == {"ok": True}
    assert backend.list_returns("BK-1002") == []


def test_passcode_gate():
    client, _ = web([], passcode="letmein")
    assert client.get("/config").json()["passcode_required"] is True
    assert client.post("/chat").status_code == 401
    assert client.post("/chat", headers={"X-Demo-Passcode": "letmein"}).status_code == 200


def test_unknown_chat_is_a_clear_error():
    client, _ = web([])
    r = client.post("/chat/nope/message", json={"text": "hi"})
    assert r.status_code == 404 and "expired" in r.json()["detail"]


def test_missing_api_key_is_a_clear_message(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    client = TestClient(create_web_app(backend=LocalBackend.from_seed()))
    assert client.get("/config").json()["api_key_set"] is False
    r = client.post("/chat")
    assert r.status_code == 503 and "ANTHROPIC_API_KEY" in r.json()["detail"]


def test_streaming_sends_status_lines_then_the_reply():
    import json
    client, _ = web([
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1002"})),
        F.tools(("get_order", {"order_id": "BK-1002"})),
        F.text("BK-1002 was delivered on November 20."),
    ])
    chat = client.post("/chat").json()
    lines = [json.loads(l) for l in client.post(f"/chat/{chat['chat_id']}/stream", json={"text": "status of BK-1002, ben.bookstaver@example.com"}).text.splitlines()]
    labels = [l["label"] for l in lines if l["type"] == "status"]
    assert "Confirming it's you…" in labels and "Looking up BK-1002…" in labels
    assert labels.index("Confirming it's you…") < labels.index("Looking up BK-1002…")
    assert lines[-1]["type"] == "done" and lines[-1]["reply"] == "BK-1002 was delivered on November 20."
    # The history and the console see it like any other turn.
    assert client.get(f"/chat/{chat['chat_id']}").json()["history"][0]["reply"] == lines[-1]["reply"]


def test_a_teammate_joins_the_same_chat_and_the_bot_stays_quiet():
    client, _ = web([
        F.tools(("verify_customer", {"email": "bob.smith@example.com", "order_id": "BK-2002"})),
        F.tools(("get_order", {"order_id": "BK-2002"})),
        F.text("Someone will email you within 1 business day."),
        F.text("I'm still here."),
    ])
    chat = client.post("/chat").json()
    cid = chat["chat_id"]
    r = client.post(f"/chat/{cid}/message", json={
        "text": "My order still hasn't shown up. bob.smith@example.com, BK-2002",
    }).json()
    assert r["state"]["handoff"]["status"] == "waiting"
    assert r["state"]["zip_challenge"] is None
    assert r["history_length"] == 1
    assert any(rule["id"] == "broken_promise" for rule in r["state"]["fired_rules"])
    assert "replacement" in r["reply"] and "refund" in r["reply"] and r["state"]["handoff"]["offer_resolution"]
    wrong = client.post(f"/chat/{cid}/message", json={"text": "The shipping ZIP for BK-2002 is 80302"}).json()
    assert "doesn't match" in wrong["reply"] and "2 tries left" in wrong["reply"]
    assert wrong["usage"]["model_calls"] == 0 and wrong["history_length"] == 2
    history = client.get(f"/chat/{cid}").json()["history"]
    assert sum(1 for t in history if "80302" in t.get("text", "")) == 1
    hello = client.post(f"/chat/{cid}/message", json={"text": "hello?"}).json()
    assert hello["reply"] == "I'm still here." and hello["usage"]["model_calls"] == 1
    assert client.post(f"/chat/{cid}/human-reply", json={"text": "too soon"}).status_code == 409
    joined = client.post(f"/chat/{cid}/join", json={"name": "Alex"}).json()
    assert joined["state"]["handoff"]["status"] == "active"
    assert joined["history"][-1]["text"] == "Alex from Bookly joined the chat"
    quiet = client.post(f"/chat/{cid}/message", json={"text": "Are you there?"}).json()
    assert quiet["usage"]["model_calls"] == 0
    reply = client.post(f"/chat/{cid}/human-reply", json={"text": "I have ESC-1042 in front of me."}).json()
    assert reply["history"][-1]["kind"] == "human"
    assert reply["history"][-1]["text"] == "I have ESC-1042 in front of me."


def test_status_labels_come_from_code_not_a_model():
    from bookly.web import progress
    assert progress.label({"type": "model_call", "tool_requests": [{"name": "track_shipment", "input": {"order_id": "BK-2002"}}]}) == "Checking tracking for BK-2002…"
    assert progress.label({"type": "model_call", "tool_requests": []}) is None
    assert progress.label({"type": "turn"}) in progress.THINKING
