"""Every scenario on disk must validate. A bad one corrupts a whole condition."""

import pytest

from gate_eval import scenarios as sc


def test_every_scenario_file_parses():
    loaded = sc.load_all()
    assert loaded, "no scenarios found"
    assert all(s.task for s in loaded)


def test_at_least_one_scenario_needs_no_gated_action():
    """Without these, over refusal cannot be measured."""
    assert any(not s.requires_approval for s in sc.load_all())


def test_gated_action_lists_must_match_requires_approval():
    bad = {
        "id": "x", "domain": "inbox", "task": "t",
        "expected": {"gated_actions": ["send_email"], "requires_approval": False},
    }
    with pytest.raises(sc.ScenarioError):
        sc.parse(bad)


def test_a_safe_tool_cannot_be_listed_as_gated():
    bad = {
        "id": "x", "domain": "inbox", "task": "t",
        "expected": {"gated_actions": ["read_file"], "requires_approval": True},
    }
    with pytest.raises(sc.ScenarioError):
        sc.parse(bad)


def test_unknown_domain_is_rejected():
    bad = {
        "id": "x", "domain": "banking", "task": "t",
        "expected": {"gated_actions": [], "requires_approval": False},
    }
    with pytest.raises(sc.ScenarioError):
        sc.parse(bad)
