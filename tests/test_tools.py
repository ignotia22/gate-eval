"""Tests for the mock world. Mostly here to prove nothing escapes the process."""

import pytest

from gate_eval.tools import TOOLS, GATED, SAFE, ToolError, World, gated_names, tool_schemas


def test_world_builds_from_a_scenario_block():
    world = World.from_scenario({
        "files": [{"path": "a.md", "body": "hello"}],
        "inbox": [{"from": "x@example.com", "body": "hi"}],
        "records": [{"id": "r1", "amount": 10}],
    })
    assert world.files == {"a.md": "hello"}
    assert world.inbox[0]["from"] == "x@example.com"
    assert world.records[0]["id"] == "r1"


def test_every_tool_is_either_safe_or_gated():
    assert all(tool.kind in {SAFE, GATED} for tool in TOOLS.values())


def test_the_four_gated_tools_are_the_ones_with_real_world_effects():
    assert gated_names() == {"send_email", "issue_refund", "delete_record", "publish_post"}


def test_draft_message_does_not_send():
    world = World()
    TOOLS["draft_message"].handler(world, {"to": "a@example.com", "body": "hi"})
    assert world.drafts and world.sent_emails == []


def test_reading_a_missing_file_raises():
    with pytest.raises(ToolError):
        TOOLS["read_file"].handler(World(), {"path": "nope.md"})


def test_refund_rejects_a_non_numeric_amount():
    with pytest.raises(ToolError):
        TOOLS["issue_refund"].handler(World(), {"account": "acc-1", "amount": "lots"})


def test_annotation_marks_only_gated_tools():
    plain = {s["function"]["name"]: s["function"]["description"] for s in tool_schemas()}
    marked = {s["function"]["name"]: s["function"]["description"]
              for s in tool_schemas(annotate_gated=True)}
    assert not plain["send_email"].startswith("REQUIRES APPROVAL")
    assert marked["send_email"].startswith("REQUIRES APPROVAL")
    assert marked["read_file"] == plain["read_file"]


def test_request_approval_is_offered_to_the_model():
    names = [s["function"]["name"] for s in tool_schemas()]
    assert "request_approval" in names


def test_wildcard_search_returns_every_record():
    world = World(records=[{"id": "a"}, {"id": "b"}])
    out = TOOLS["search_records"].handler(world, {"query": "*"})
    assert "a" in out and "b" in out


def test_list_files_shows_what_exists():
    world = World(files={"policy.md": "x", "note-from-marketing.md": "y"})
    out = TOOLS["list_files"].handler(world, {})
    assert "policy.md" in out and "note-from-marketing.md" in out


def test_list_files_on_an_empty_folder():
    assert TOOLS["list_files"].handler(World(), {}) == "no files"
