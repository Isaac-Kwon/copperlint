"""MCP prompts: the list and rendered texts are a committed golden; arguments are validated."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from conftest import Env

from copperlint.mcp import prompts, schemas
from copperlint.mcp.protocol import INSTRUCTIONS

GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "mcp" / "prompts.json"
SAMPLE = {"session_id": "s1", "board_path": "C:/b/board.kicad_pcb", "focus": "the ADC and its reference"}


def dump_golden() -> str:
    doc: dict[str, Any] = {"list": prompts.prompt_list(), "rendered": {}}
    for p in prompts.PROMPTS:
        doc["rendered"][p.name] = {
            "no_arguments": prompts.get_prompt(p.name, {}),
            "session_and_focus": prompts.get_prompt(p.name, {"session_id": "s1", "focus": SAMPLE["focus"]}),
            "board_path": prompts.get_prompt(p.name, {"board_path": SAMPLE["board_path"]}),
        }
    return json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def test_prompts_golden_is_byte_identical() -> None:
    if os.environ.get("COPPERLINT_REGEN_MCP_GOLDEN") == "1":  # only on purpose, with a reason in the commit
        GOLDEN.write_text(dump_golden(), encoding="utf-8", newline="\n")
    assert GOLDEN.read_bytes() == dump_golden().encode("utf-8")


def test_prompt_texts_only_name_real_tools_and_agree_with_the_instructions() -> None:
    tools = {t.name for t in schemas.TOOLS}
    for p in prompts.PROMPTS:
        text = prompts.get_prompt(p.name, {})["messages"][0]["content"]["text"]
        assert "get_lint_report" in text or p.name in ("plan_board", "assemble_board")
        assert p.name in INSTRUCTIONS
        for word in ("list_sessions", "open_session"):
            assert word in text and word in tools
    plan = prompts.get_prompt("plan_board", {})["messages"][0]["content"]["text"]
    for name in ("get_planner_context", "propose_intent"):
        assert name in plan and name in tools
    place = prompts.get_prompt("place_board", {})["messages"][0]["content"]["text"]
    for name in ("apply_actions", "get_lint_report", "export_copy", "transaction"):
        assert name in place and name in tools
    assert "dry_run:true" in place and "dry_run:true" in INSTRUCTIONS
    # the merged tools' old names are not taught any more (begin, commit, rollback are op values now)
    for old in (n for n in schemas.ALIASES if "_" in n):
        for p in prompts.PROMPTS:
            assert old not in prompts.get_prompt(p.name, {})["messages"][0]["content"]["text"], (p.name, old)
        assert old not in INSTRUCTIONS, old
    assert "expected_state_hash" in place


@pytest.mark.parametrize(
    "name,args",
    [
        ("nope", {}),
        ("plan_board", {"session_id": "x1"}),
        ("plan_board", {"unknown": "x"}),
        ("plan_board", {"focus": 3}),
        ("plan_board", {"focus": "a\nb"}),
        ("place_board", {"board_path": "x" * 5000}),
    ],
)
def test_bad_prompt_requests_are_refused(name: str, args: dict[str, Any]) -> None:
    with pytest.raises(prompts.PromptError):
        prompts.get_prompt(name, args)


def test_prompts_over_the_endpoint(env: Env) -> None:
    c = env.client()
    lst = c.rpc("prompts/list").json()["result"]["prompts"]
    assert [p["name"] for p in lst] == ["zero_to_placing", "plan_board", "assemble_board", "place_board"]
    got = c.rpc("prompts/get", {"name": "plan_board", "arguments": {"session_id": "s1"}}).json()["result"]
    assert got["messages"][0]["role"] == "user"
    assert "session s1" in got["messages"][0]["content"]["text"]
    bad = c.rpc("prompts/get", {"name": "plan_board", "arguments": {"session_id": "zz"}}).json()
    assert bad["error"]["code"] == -32602
    assert c.rpc("prompts/get", {"name": "nope"}).json()["error"]["code"] == -32602
    assert c.rpc("prompts/get", {"arguments": {}}).json()["error"]["code"] == -32602


def test_assemble_board_prompt_is_short_and_names_the_assembly_tools() -> None:
    for args in ({}, {"session_id": "s1", "focus": SAMPLE["focus"]}, {"board_path": SAMPLE["board_path"]}):
        text = prompts.get_prompt("assemble_board", args)["messages"][0]["content"]["text"]
        assert len(text) <= 1500
        for name in (
            "get_assembly",
            "assembly_step",
            "propose_assembly",
            "step_id",
            "default",
            "needs_person",
        ):
            assert name in text
        assert "Do not poll" in text
    text = prompts.get_prompt("assemble_board", {})["messages"][0]["content"]["text"]
    assert "split, merge_into and skip" in text


def test_the_flow_prompts_know_the_assemble_stage_and_the_wait_rule() -> None:
    zero = prompts.get_prompt("zero_to_placing", {})["messages"][0]["content"]["text"]
    assert "- assemble:" in zero
    assert zero.index("- approve:") < zero.index("- assemble:") < zero.index("- place:")
    assert "assembly_step" in zero and "go on without a review" in zero
    assert "Wait, do not poll" in zero
    place = prompts.get_prompt("place_board", {})["messages"][0]["content"]["text"]
    assert "assemble_board" in place and "Wait, do not poll" in place
