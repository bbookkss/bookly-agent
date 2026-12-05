"""The CX-owned docs: placeholders resolve, and policy numbers can't be hard-coded where they'd drift."""

import dataclasses
import re

import pytest

from bookly import knowledge, policy
from bookly.config import KNOWLEDGE_DIR, PROCEDURES_DIR


def test_every_doc_renders_with_no_leftover_placeholders():
    for doc in knowledge.all_knowledge() + knowledge.load_procedures():
        assert "{{" not in doc.text, doc.name


def test_unknown_placeholder_is_an_error():
    with pytest.raises(knowledge.TemplateError, match="return_windw_days"):
        knowledge.render("{{return_windw_days}} days", policy.SETTINGS.template_values())


def test_docs_show_the_enforced_values():
    text = " ".join(d.text for d in knowledge.all_knowledge())
    assert f"within {policy.SETTINGS.return_window_days} days of delivery" in text
    assert policy.SETTINGS.return_refund_timeline in text
    assert f"{policy.SETTINGS.late_threshold_business_days} or more business days" in text


def test_a_policy_edit_flows_into_the_docs(monkeypatch):
    monkeypatch.setattr(policy, "SETTINGS", dataclasses.replace(policy.SETTINGS, return_window_days=45))
    returns = next(d for d in knowledge.all_knowledge() if d.name == "returns_refunds")
    assert "within 45 days of delivery" in returns.text


def test_enforced_values_are_not_hard_coded_in_source():
    """A CX lead typing '30 days' straight into a doc would silently drift from policy.toml.

    Only values code enforces are checked. Informational facts like typical ship time are fine as text.
    """
    s = policy.SETTINGS
    enforced = [
        rf"\b{s.return_window_days}[\s-]*days?\b",
        rf"\b{s.late_threshold_business_days}\s+or\s+more\s+business\s+days\b",
        re.escape(s.return_refund_timeline),
        re.escape(s.cancel_refund_timeline),
        re.escape(s.support_email),
    ]
    for folder in (KNOWLEDGE_DIR, PROCEDURES_DIR):
        for f in folder.glob("*.md"):
            raw = f.read_text()
            for pattern in enforced:
                assert not re.search(pattern, raw, re.IGNORECASE), (
                    f"{f.name} hard-codes an enforced value ({pattern}); use a {{{{placeholder}}}} from policy.toml"
                )


def test_hard_coding_check_catches_a_typed_value(tmp_path, monkeypatch):
    (tmp_path / "bad.md").write_text("# Bad\n\n## Window\nReturns within 30 days.\n")
    monkeypatch.setattr("tests.test_knowledge.KNOWLEDGE_DIR", tmp_path)
    with pytest.raises(AssertionError, match="bad.md"):
        test_enforced_values_are_not_hard_coded_in_source()


def test_sections_are_citable():
    ids = [s.id for d in knowledge.all_knowledge() for s in d.sections()]
    assert "Returns and refunds > Return window" in ids
    assert len(ids) == len(set(ids)), "section headings must be unique to be citable"
    assert all(s.text for d in knowledge.all_knowledge() for s in d.sections())


def test_full_context_returns_every_doc_regardless_of_question():
    assert [d.name for d in knowledge.load_knowledge("anything")] == [d.name for d in knowledge.all_knowledge()]
