"""The agent loop, end to end, with a scripted fake Claude. Real tools, real guardrails, no API calls."""

import anthropic
import httpx
import pytest

from bookly import agent as agent_mod
from bookly import limits
from bookly.agent import Agent
from tests import fake_llm as F
from tests.conftest import BOB, BEN, TODAY, Orders


def make_agent(script, **kw) -> tuple[Agent, F.FakeLLM]:
    llm = F.FakeLLM(script)
    return Agent(llm=llm, today=TODAY, model="claude-opus-5-5", effort="medium", **kw), llm


def events(result, kind):
    return [e for e in result.trace if e["type"] == kind]


# --- basics ----------------------------------------------------------------


def test_clarifying_question_is_a_plain_text_turn():
    a, llm = make_agent([F.text("I can help. What's the email on your account and an order number?")])
    r = a.respond("I want my money back")
    assert r.reply.startswith("I can help")
    assert r.usage["model_calls"] == 1
    assert r.state["turn"] == 1


def test_request_shape_cached_prompt_strict_tools_fallbacks():
    a, llm = make_agent([F.text("Hi!")])
    a.respond("hello")
    req = llm.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "<knowledge_base>" in req["system"][0]["text"] and "<procedures>" in req["system"][0]["text"]
    assert all(t["strict"] is True for t in req["tools"])
    assert req["fallbacks"] == "default" and req["betas"]
    assert req["output_config"] == {"effort": "medium"}


def test_system_prompt_is_identical_across_requests():
    """Any byte change would break the prompt cache."""
    a, llm = make_agent([F.text("one"), F.text("two")])
    a.respond("hi")
    a.respond("again")
    assert llm.requests[0]["system"] == llm.requests[1]["system"]
    assert llm.requests[0]["tools"] == llm.requests[1]["tools"]


def test_history_is_append_only():
    a, llm = make_agent([
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1002"})),
        F.text("You're verified."),
        F.text("Anything else?"),
    ])
    a.respond("ben.bookstaver@example.com BK-1002")
    a.respond("thanks")
    for earlier, later in zip(llm.requests, llm.requests[1:]):
        n = len(earlier["messages"])
        assert later["messages"][:n] == earlier["messages"]


def test_unknown_model_gets_no_fallback_params():
    a, llm = make_agent([F.text("hi")])
    a.model = "some-other-model"
    a.respond("hello")
    assert "fallbacks" not in llm.requests[0] and "betas" not in llm.requests[0]


# --- tool use --------------------------------------------------------------


def test_tool_round_trip_where_is_my_order():
    a, llm = make_agent([
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1001"})),
        F.tools(("get_order", {"order_id": "BK-1001"})),
        F.text("Your order BK-1001 shipped with UPS and should arrive 2026-12-04."),
    ])
    r = a.respond("Where's my order? ben.bookstaver@example.com, BK-1001")
    assert [e["name"] for e in events(r, "tool_call")] == ["verify_customer", "get_order"]
    assert all(e["ok"] for e in events(r, "tool_call"))
    assert r.state["verified_email"] == BEN
    # The tool result went back to Claude, matched to its request.
    second = llm.requests[1]["messages"]
    assert second[-1]["content"][0]["type"] == "tool_result"
    assert '"verified": true' in second[-1]["content"][0]["content"]


def test_parallel_tool_calls_return_in_one_message():
    a, llm = make_agent([
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1002"})),
        F.tools(("get_order", {"order_id": "BK-1002"}), ("get_order", {"order_id": "BK-1004"})),
        F.text("Here are both orders."),
    ])
    a.respond("check BK-1002 and BK-1004, ben.bookstaver@example.com")
    last = llm.requests[2]["messages"][-1]
    assert [b["type"] for b in last["content"]] == ["tool_result", "tool_result"]


def test_guardrail_refusal_is_sent_back_as_an_error_the_model_can_recover_from():
    a, llm = make_agent([
        F.tools(("list_orders", {})),
        F.text("First I need your email and an order number."),
    ])
    r = a.respond("list my orders")
    [call] = events(r, "tool_call")
    assert call["ok"] is False and call["result"]["error"]["code"] == "NOT_VERIFIED"
    block = llm.requests[1]["messages"][-1]["content"][0]
    assert block["is_error"] is True


def test_cannot_confirm_in_the_same_turn_even_if_the_model_tries():
    """The core money guardrail, exercised through the real loop."""
    a, llm = make_agent([
        # Turn 1: verify, check, propose, and (wrongly) try to confirm immediately.
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1002"})),
        F.tools(("check_return_eligibility", {"order_id": "BK-1002", "skus": []})),
        F.tools(("propose_action", {"action": "return", "order_id": "BK-1002", "skus": ["HC-SAS-02"], "reason": "dupe"})),
        F.tools(("confirm_action", {"proposal_id": "P-1"})),
        F.text("Return Salt and Signal from BK-1002 for a $28.00 refund. Shall I go ahead?"),
        # Turn 2: customer said yes.
        F.tools(("confirm_action", {"proposal_id": "P-1"})),
        F.text("Done. Your return number is RMA-1002-1."),
    ])
    r1 = a.respond("Return Salt and Signal from BK-1002, ben.bookstaver@example.com")
    early = events(r1, "tool_call")[-1]
    assert early["name"] == "confirm_action" and early["result"]["error"]["code"] == "AWAITING_CUSTOMER_CONFIRMATION"
    assert Orders(a.api).order("BK-1002")["items"][0].get("return_id") is None

    r2 = a.respond("Yes please")
    assert events(r2, "tool_call")[-1]["ok"] is True
    assert Orders(a.api).order("BK-1002")["items"][0]["return_id"] == "RMA-1002-1"
    assert r2.reply == "Done. Your return number is RMA-1002-1."


def test_handler_crash_becomes_a_tool_error_not_a_crash(monkeypatch):
    def boom(ctx, **kw):
        raise RuntimeError("db down")
    monkeypatch.setitem(agent_mod.run_tool.__globals__["HANDLERS"], "send_password_reset", boom)
    a, _ = make_agent([F.tools(("send_password_reset", {"email": BEN})), F.text("Something went wrong, sorry.")])
    r = a.respond("reset my password")
    assert events(r, "tool_call")[0]["result"]["error"]["code"] == "TOOL_FAILED"
    assert events(r, "error")[0]["where"] == "send_password_reset"


# --- grounding -------------------------------------------------------------


def test_made_up_amount_triggers_one_revision():
    a, llm = make_agent([
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1002"})),
        F.tools(("check_return_eligibility", {"order_id": "BK-1002", "skus": []})),
        F.text("You'd get $64.00 back."),        # wrong: tools said $78.00 total, $28/$18/$32 per item
        F.text("You'd get $78.00 back for all three."),
    ])
    r = a.respond("how much would I get back for BK-1002? ben.bookstaver@example.com")
    checks = events(r, "grounding")
    assert [c["ok"] for c in checks] == [False, True]
    assert checks[0]["unsupported"] == ["$64.00"]
    assert r.reply == "You'd get $78.00 back for all three."
    # The revision request carried a system note, and the bad draft was never added to history.
    revision_msgs = llm.requests[-1]["messages"]
    assert revision_msgs[-1]["role"] == "system" and "$64.00" in revision_msgs[-1]["content"]
    assert not any("$64.00" in str(m["content"]) for m in revision_msgs if m["role"] == "assistant")


def test_still_ungrounded_after_revision_sends_safe_fallback_and_history_stays_valid():
    a, llm = make_agent([
        F.text("Your order BK-9999 is on its way."),
        F.text("Your order BK-9999 is definitely on its way."),
        F.text("Sure, what's your email?"),
    ])
    r = a.respond("where is my order")
    assert r.reply == agent_mod.REPLY_UNVERIFIED
    a.respond("next message")  # FakeLLM validates the history on this request
    assert a.messages[-1]["role"] == "assistant"


def test_ids_and_amounts_the_customer_typed_are_allowed():
    a, _ = make_agent([F.text("I can look into BK-7777 and the $12.50 charge once you're verified.")])
    r = a.respond("I was charged $12.50 on order BK-7777")
    assert events(r, "grounding")[0]["ok"] is True


def test_policy_amounts_from_knowledge_base_are_allowed():
    a, _ = make_agent([F.text("Shipping is $4.99, free on orders of $35 or more.")])
    assert a.respond("how much is shipping").reply.startswith("Shipping is $4.99")


# --- failure handling ------------------------------------------------------


def test_refusal_gets_a_polite_reply_and_conversation_continues():
    a, _ = make_agent([F.refusal(), F.text("Sure, what's your order number?")])
    assert a.respond("something off-limits").reply == agent_mod.REPLY_REFUSED
    assert a.respond("ok, where's my order").reply.startswith("Sure")


def test_api_error_does_not_crash_and_conversation_continues():
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    a, _ = make_agent([err, F.text("Back now. How can I help?")])
    assert a.respond("hello").reply == agent_mod.REPLY_API_ERROR
    assert a.respond("hello?").reply.startswith("Back now")


def test_model_call_cap_stops_a_runaway_loop(monkeypatch):
    monkeypatch.setattr(limits, "MAX_MODEL_CALLS_PER_TURN", 3)
    a, _ = make_agent([F.tools(("list_orders", {}))] * 3 + [F.text("Recovered.")])
    r = a.respond("loop forever")
    assert r.reply == agent_mod.REPLY_STUCK and r.usage["model_calls"] == 3
    assert a.respond("try again").reply == "Recovered."  # history still valid


def test_max_tokens_cutoff_is_not_added_to_history():
    # Cut off while writing a tool call: keeping it would leave a tool_use with no result.
    cut_off = F.tools(("get_order", {"order_id": "BK-10"}), preamble="Let me check")
    cut_off.stop_reason = "max_tokens"
    a, _ = make_agent([cut_off, F.text("Ok.")])
    assert a.respond("hi").reply == agent_mod.REPLY_STUCK
    assert a.respond("hi again").reply == "Ok."


def test_message_and_conversation_limits(monkeypatch):
    a, llm = make_agent([F.text("ok")])
    assert a.respond("x" * (limits.MAX_MESSAGE_CHARS + 1)).reply == agent_mod.REPLY_TOO_LONG
    assert llm.requests == []  # rejected before any model call
    monkeypatch.setattr(limits, "MAX_TURNS_PER_CONVERSATION", 1)
    a.respond("first")
    assert a.respond("second").reply == agent_mod.REPLY_CONVERSATION_LIMIT


def test_trace_records_the_turn():
    a, _ = make_agent([F.tools(("send_password_reset", {"email": BEN})), F.text("If an account exists, a link is on its way.")])
    r = a.respond("reset my password, ben.bookstaver@example.com")
    assert [e["type"] for e in r.trace] == ["turn", "model_call", "tool_call", "model_call", "grounding", "reply"]
    assert r.usage["cache_read"] == 1800


def test_missed_followup_is_escalated_even_if_the_model_only_promises_an_email():
    a, llm = make_agent([
        F.tools(("verify_customer", {"email": BOB, "order_id": "BK-2002"})),
        F.tools(("get_order", {"order_id": "BK-2002"})),
        F.text("Someone will email you within 1 business day."),
        F.text("I'm still here. A teammate will take it from here."),
    ])
    r = a.respond("Where is my order? bob.smith@example.com, BK-2002")
    rules = [e["id"] for e in events(r, "escalation_rule")]
    assert "broken_promise" in rules
    assert any(e["name"] == "escalate_to_human" and e["ok"] for e in events(r, "tool_call"))
    assert r.state["handoff"]["status"] == "waiting"
    assert r.state["zip_challenge"] is None
    assert "email you within" not in r.reply
    assert "ESC-1042" in r.reply
    assert "replacement" in r.reply and "refund" in r.reply and "carrier" in r.reply
    assert "can't do those myself" in r.reply
    rule = next(item for item in r.state["fired_rules"] if item["id"] == "broken_promise")
    assert "Bob's open request from Nov 24 (ESC-1042)" in rule["why"]
    assert "6 business days" in rule["why"]
    assert "support.follow_up_sla_business_days" in rule["why"]
    assert "before the order lookup" in rule["found"]
    # While nobody has joined, a simple question still reaches the model. The widget says "waiting" once.
    quiet = a.respond("Are you still there?")
    assert quiet.usage["model_calls"] == 1 and quiet.reply == "I'm still here. A teammate will take it from here."
    assert len(llm.requests) == 4


def test_a_written_record_still_sends_after_the_handoff():
    a, _ = make_agent([
        F.tools(("verify_customer", {"email": BOB, "order_id": "BK-2002"})),
        F.text("A teammate will join this chat."),
        F.text("I sent it to the email on your account."),
    ])
    a.respond("Where is my order? bob.smith@example.com, BK-2002")
    r = a.respond("Please email me a record of this chat")
    sent = [m for m in a.state.outbox if m["type"] == "conversation_record"]
    assert sent and sent[0]["to"] == BOB and sent[0]["ticket_id"]
    assert r.usage["model_calls"] == 1
    assert "which email" not in r.reply.lower()


def test_a_zip_submitted_after_handoff_gets_a_clear_answer():
    a, llm = make_agent([
        F.tools(("verify_customer", {"email": BOB, "order_id": "BK-2002"})),
        F.tools(("get_order", {"order_id": "BK-2002"})),
        F.text("Someone will email you within 1 business day."),
        F.text("I'm still here."),
    ])
    handed = a.respond("Where is my order? bob.smith@example.com, BK-2002")
    assert handed.state["handoff"]["status"] == "waiting"
    assert handed.state["zip_challenge"] is None
    # 80302 is Ben's ZIP, not Bob's. The customer still gets a straight answer, and the model stays out.
    wrong = a.respond("The shipping ZIP for BK-2002 is 80302")
    assert wrong.usage["model_calls"] == 0
    assert "doesn't match" in wrong.reply and "2 tries left" in wrong.reply
    assert a.state.zip_challenge is None
    hello = a.respond("hello?")
    assert hello.reply == "I'm still here." and hello.usage["model_calls"] == 1
    match = a.respond("The shipping ZIP for BK-2002 is 78701")
    assert "matches" in match.reply and "BK-2002" in a.state.postal_verified
    # The handoff turn is three model calls, hello is one, and neither ZIP called the model.
    assert len(llm.requests) == 4
    # Three misses locks the chat. A later correct ZIP is told that, not silently dropped.
    locked_agent, _ = make_agent([
        F.tools(("verify_customer", {"email": BOB, "order_id": "BK-2002"})),
        F.tools(("get_order", {"order_id": "BK-2002"})),
        F.text("Someone will email you within 1 business day."),
    ])
    locked_agent.respond("Where is my order? bob.smith@example.com, BK-2002")
    assert "2 tries left" in locked_agent.respond("The shipping ZIP for BK-2002 is 11111").reply
    assert "1 try left" in locked_agent.respond("The shipping ZIP for BK-2002 is 22222").reply
    assert "no tries left" in locked_agent.respond("The shipping ZIP for BK-2002 is 33333").reply
    assert "no tries left" in locked_agent.respond("The shipping ZIP for BK-2002 is 78701").reply
    assert "BK-2002" not in locked_agent.state.postal_verified


def test_rule_reasons_quote_the_message_the_count_and_the_open_ticket():
    from datetime import date

    from bookly import escalation, policy

    today = date(2026, 12, 2)
    tickets = [{
        "ticket_id": "ESC-1042", "order_id": "BK-2002", "status": "open",
        "created_at": "2026-11-24", "subject": "My order still hasn't arrived",
    }]
    missed = escalation.evaluate(
        "Where is BK-2002", today, selected_order_id="BK-2002", open_tickets=tickets,
        frustration_score=0, created_here=set(), customer_name="Bob",
    )
    broken = next(hit for hit in missed if hit.id == "broken_promise")
    age = policy.business_days_between(date(2026, 11, 24), today)
    assert age == 6
    assert f"for {age} business days" in broken.why
    assert f"Policy allows {policy.SETTINGS.follow_up_sla_business_days} (support.follow_up_sla_business_days)" in broken.why
    assert not any(hit.id == "repeat_contact" for hit in missed)

    fresh = [{
        "ticket_id": "ESC-2000", "order_id": "BK-1001", "status": "open",
        "created_at": "2026-12-02", "subject": "Where is it",
    }]
    repeat = escalation.evaluate(
        "any update on BK-1001", today, selected_order_id="BK-1001", open_tickets=fresh,
        frustration_score=0, created_here=set(), customer_name="Ben",
    )
    assert repeat[0].id == "repeat_contact" and "ESC-2000" in repeat[0].why and "Ben's" in repeat[0].why

    asked = escalation.evaluate(
        "just let me talk to a person", today, selected_order_id=None,
        open_tickets=[], frustration_score=0, created_here=set(),
    )
    human = next(hit for hit in asked if hit.id == "asked_for_human")
    assert "talk to a person" in human.why and "Matched in the message" in human.found
    frustrated = escalation.evaluate(
        "hello", today, selected_order_id=None, open_tickets=[],
        frustration_score=policy.SETTINGS.frustration_turns, created_here=set(),
    )
    assert frustrated[0].id == "sustained_frustration"
    assert "escalation.frustration_turns" in frustrated[0].why

    address = escalation.evaluate(
        "please change my address", today, selected_order_id=None, open_tickets=[],
        frustration_score=0, created_here=set(),
    )
    assert address[0].id == "cannot_change_address"
    assert "shipping address" in address[0].why and "message they just sent" in address[0].found


def test_a_choice_during_the_wait_is_noted_and_actions_are_refused():
    a, _ = make_agent([
        F.tools(("verify_customer", {"email": BOB, "order_id": "BK-2002"})),
        F.tools(("get_order", {"order_id": "BK-2002"})),
        F.text("Someone will email you within 1 business day."),
        F.tools(("get_order", {"order_id": "BK-2002"})),
        F.text("I can't look that up. A teammate will ship the replacement."),
    ])
    first = a.respond("Where is my order? bob.smith@example.com, BK-2002")
    assert first.state["handoff"]["offer_resolution"] is True
    second = a.respond("Ship a replacement")
    assert second.state["handoff"]["preference"] == "replacement"
    assert "ship a replacement" in second.state["handoff"]["summary"]
    noted = [e for e in events(second, "tool_call") if e["name"] == "note_handoff_choice"]
    assert noted and noted[0]["ok"] and noted[0]["result"]["line"] == "Noted Bob's choice (replacement) on the handoff for the teammate."
    blocked = [e for e in events(second, "tool_call") if e["name"] == "get_order"]
    assert blocked and not blocked[0]["ok"] and blocked[0]["result"]["error"]["code"] == "HANDOFF_WAITING"
    assert any("ship a replacement" in t["summary"] for t in a.api.list_tickets("CUS-002"))
    a.state.handoff["status"] = "active"
    a.state.handoff["agent_name"] = "Alex"
    quiet = a.respond("Are you there?")
    assert quiet.usage["model_calls"] == 0 and quiet.reply == ""


def test_a_typed_zip_is_checked_before_the_model_replies():
    a, _ = make_agent([
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1001"})),
        F.tools(("get_order", {"order_id": "BK-1001"})),
        F.text("I can share the status now. What's the shipping ZIP?"),
        F.text("Thanks, that ZIP matches."),
    ])
    first = a.respond("Where is BK-1001 and what's the tracking number? ben.bookstaver@example.com")
    assert "1Z84" not in first.reply and a.state.zip_challenge == "BK-1001"
    second = a.respond("The shipping ZIP for BK-1001 is 80302")
    assert any(e["name"] == "confirm_shipping_zip" and e["ok"] for e in events(second, "tool_call"))
    assert "BK-1001" in a.state.postal_verified


def test_trace_shows_the_http_calls_each_tool_made():
    a, _ = make_agent([
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1002"})),
        F.text("Verified."),
    ])
    r = a.respond("ben.bookstaver@example.com BK-1002")
    [call] = events(r, "tool_call")
    paths = [(c["method"], c["path"], c["status"]) for c in call["api_calls"]]
    assert paths == [
        ("GET", "/orders/BK-1002", 200),
        ("GET", "/accounts/customers/lookup", 200),
        ("GET", "/support/tickets", 200),
    ]


def test_a_repeat_lookup_is_answered_from_context():
    a, _ = make_agent([
        F.tools(("verify_customer", {"email": BEN, "order_id": "BK-1002"})),
        F.tools(("get_order", {"order_id": "BK-1002"})),
        F.text("BK-1002 was delivered on November 20."),
        F.tools(("get_order", {"order_id": "BK-1002"})),
        F.text("It was delivered on November 20."),
    ])
    a.respond("What's the status of BK-1002? ben.bookstaver@example.com")
    second = a.respond("Sorry, when was that again?")
    again = [e for e in events(second, "tool_call") if e["name"] == "get_order"]
    assert again and again[0].get("from_context") and again[0]["api_calls"] == []
