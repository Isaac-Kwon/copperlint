"""Variants over MCP: an agent runs them with ``run_placer variants`` and reads them with ``get_assembly``;
no tool picks or applies one, and the tools list stays under its byte budget."""

from __future__ import annotations

import json

import pytest
from conftest import Env

from copperlint.mcp import schemas

LIST_BYTES_LIMIT = 31_000
"""The budget ``test_tools_list_matches_catalogue`` checks (compact JSON of the tools list)."""


def test_run_placer_with_variants_starts_a_job_and_applies_nothing(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    out = c.ok("run_placer", variants=4)
    assert out["job"] == "job-9" and out["variants"] == 4 and "mode" not in out
    args, actor = env.board.variant_runs[-1]
    assert args == {"n": 4, "scope": "board"} and actor.startswith("agent:")
    assert env.board.placer_calls == [] and env.board.commits_pushed == 0
    c.ok("run_placer", variants=2, scope={"cluster": "c1"}, seed=7)
    assert env.board.variant_runs[-1][0] == {"n": 2, "scope": "c1", "seed": 7}


@pytest.mark.parametrize("scope", [{"refs": ["C3"]}, {"ids": ["c1"]}])
def test_run_placer_variants_refuse_refs_and_ids_scopes(env: Env, scope: dict[str, list[str]]) -> None:
    c = env.client()
    env.open_board(c)
    c.err("run_placer", "invalid_arguments", variants=3, scope=scope)
    assert env.board.variant_runs == []


@pytest.mark.parametrize("n", [1, 9])
def test_run_placer_variants_count_is_two_to_eight(env: Env, n: int) -> None:
    c = env.client()
    env.open_board(c)
    c.err("run_placer", "invalid_arguments", variants=n)


def test_get_assembly_names_the_variants_kind() -> None:
    props = schemas.input_schema("get_assembly")["properties"]
    assert "variants" in props["kind"]["enum"]
    assert schemas.input_schema("run_placer")["properties"]["variants"] == {
        "type": "integer",
        "minimum": 2,
        "maximum": 8,
    }


def test_no_tool_picks_or_applies_a_variant() -> None:
    assert not [n for n in schemas.TOOL_NAMES if "variant" in n or n in ("pick_variant", "apply_variant")]


def test_the_tools_list_stays_under_its_budget() -> None:
    tools = schemas.tool_list()
    assert len(json.dumps(tools, separators=(",", ":"))) < LIST_BYTES_LIMIT
