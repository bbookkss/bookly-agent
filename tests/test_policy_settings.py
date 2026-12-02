"""The CX-owned policy file: edits change behavior, but only within limits code enforces."""

import dataclasses
import tomllib

import pytest

from bookly import policy
from bookly.policy import POLICY_PATH, PolicyConfigError, PolicySettings
from tests.conftest import TODAY


def raw():
    return tomllib.loads(POLICY_PATH.read_text())


def test_shipped_policy_file_is_valid():
    s = PolicySettings.load()
    assert s.return_window_days == 30
    assert s.non_returnable_formats == {"ebook"}


def test_cx_edit_changes_enforcement(store, monkeypatch):
    order = store.order("BK-1003")  # delivered 43 days ago
    assert not policy.check_item_return(order, "PB-WTR-05", TODAY).eligible

    monkeypatch.setattr(policy, "SETTINGS", dataclasses.replace(policy.SETTINGS, return_window_days=45))
    assert policy.check_item_return(order, "PB-WTR-05", TODAY).eligible


def test_cx_can_make_another_format_non_returnable(store, monkeypatch):
    monkeypatch.setattr(
        policy, "SETTINGS",
        dataclasses.replace(policy.SETTINGS, non_returnable_formats=frozenset({"ebook", "paperback"})),
    )
    r = policy.check_item_return(store.order("BK-1002"), "PB-FGQ-03", TODAY)
    assert r.reason_code == policy.NON_RETURNABLE_FORMAT
    assert r.reason == "Paperback items are not returnable."


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("returns", "window_days", 10_000),
        ("returns", "window_days", -1),
        ("returns", "window_days", "30"),
        ("returns", "window_days", True),
        ("returns", "non_returnable_formats", ["vinyl"]),
        ("returns", "refund_timeline", "  "),
        ("shipping", "late_threshold_business_days", 0),
    ],
)
def test_out_of_bounds_edits_rejected(section, key, value):
    data = raw()
    data[section][key] = value
    with pytest.raises(PolicyConfigError):
        PolicySettings.from_dict(data)


def test_missing_setting_rejected_with_clear_message():
    data = raw()
    del data["shipping"]
    with pytest.raises(PolicyConfigError, match="missing setting"):
        PolicySettings.from_dict(data)
