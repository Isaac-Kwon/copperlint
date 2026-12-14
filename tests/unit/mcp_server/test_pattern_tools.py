"""``apply_pattern`` through the MCP tools on an offline session: one step, the HARD gate, approval."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from pattern_board_builder import CHANNEL_ROLES, CHANNELS, board_text, intent, tokens
from test_planner_tools import Ctx, make_ctx

from copperlint.core.model import BoardStatic, Placement
from copperlint.mcp import schemas
from copperlint.solver.patterns import base

MEMBERS = [f"CH{k}/{r}" for k in range(1, CHANNELS + 1) for r in CHANNEL_ROLES]
STACK = -1
CALL = {"tool": "apply_pattern", "args": {"entry": "adc"}}


@pytest.fixture
def shift(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """A generator that shifts every array member by one vector (nm), mutable by the test. With
    ``STACK`` appended it puts them all on the first member instead."""
    delta = [500_000, 0]

    def fn(
        static: BoardStatic,
        placement: Placement,
        doc: Mapping[str, Any],
        entry: Mapping[str, Any],
        frozen: Mapping[int, str],
        opts: base.GenOptions,
    ) -> base.Proposal:
        keys = tokens()
        rows = [static.index[keys[m]] for m in MEMBERS]
        moves = tuple(
            (i, int(placement.x[j]) + delta[0], int(placement.y[j]) + delta[1], int(placement.rot[i]))
            for i in rows
            for j in [rows[0] if STACK in delta else i]
        )
        return base.Proposal(str(entry["id"]), "array", moves, (), ())

    monkeypatch.setattr(base, "_REGISTRY", {})
    base.register("array", fn)
    return delta


def _session(tmp_path: Path, *, approved: bool) -> Iterator[Ctx]:
    file = tmp_path / "board" / "copperlint" / "design_intent.yaml"
    make = make_ctx(tmp_path, board_text())
    x = next(make)
    file.parent.mkdir(exist_ok=True)
    file.write_text(json.dumps(intent(approved=approved)), encoding="utf-8")
    x.sid = x.c.ok("open_session", mode="offline", board_path=str(x.board), fresh=True)["session"]
    yield x
    yield from make


@pytest.fixture
def approved(tmp_path: Path) -> Iterator[Ctx]:
    yield from _session(tmp_path, approved=True)


@pytest.fixture
def proposed(tmp_path: Path) -> Iterator[Ctx]:
    yield from _session(tmp_path, approved=False)


def _summary(x: Ctx) -> dict[str, Any]:
    return x.c.ok("get_board_summary", session=x.sid)


def test_one_action_is_one_step_beyond_the_twenty_action_cap(approved: Ctx, shift: list[int]) -> None:
    before = _summary(approved)
    out = approved.c.ok("apply_actions", session=approved.sid, actions=[CALL])
    assert out["applied"] and len(MEMBERS) > 20
    assert len(out["step"]["moved_refs"]) == len(MEMBERS)
    block = out["resolved"][0]["pattern"]
    assert (block["entry"], block["moved"], block["skipped"]) == ("adc", len(MEMBERS), [])
    after = _summary(approved)
    assert after["agent"]["steps_left_session"] == before["agent"]["steps_left_session"] - 1
    assert len(after["checkpoints"]) == len(before["checkpoints"]) + 1


def test_a_hard_rise_applies_nothing(approved: Ctx, shift: list[int]) -> None:
    shift.append(STACK)  # parts moved together are left to the gate, not to the generator's screen
    before = _summary(approved)
    approved.c.err("apply_actions", "would_raise_hard", session=approved.sid, actions=[CALL])
    assert _summary(approved)["state_hash"] == before["state_hash"]


def test_a_proposed_entry_previews_but_does_not_apply(proposed: Ctx, shift: list[int]) -> None:
    before = _summary(proposed)
    dry = proposed.c.ok("apply_actions", session=proposed.sid, actions=[CALL], dry_run=True)
    assert dry["refused"] is None and dry["resolved"][0]["pattern"]["moved"] == len(MEMBERS)
    proposed.c.err("apply_actions", "pattern_not_approved", session=proposed.sid, actions=[CALL])
    assert _summary(proposed)["state_hash"] == before["state_hash"]


def test_the_action_takes_an_entry_and_no_part(approved: Ctx) -> None:
    for args in ({}, {"entry": "adc", "ref": "R101"}, {"entry": "adc", "conflict": "force"}):
        action = {"tool": "apply_pattern", "args": args}
        approved.c.err("apply_actions", "invalid_arguments", session=approved.sid, actions=[action])


def test_run_placer_lists_patterns() -> None:
    prop = schemas.BY_NAME["run_placer"].input["properties"]["patterns"]
    assert (prop["enum"], prop["default"]) == (["rigid", "off"], "rigid")


def test_run_placer_holds_the_patterns_that_are_in_shape(approved: Ctx) -> None:
    """The real constraint module on the ideal board: the array and the mirror stay rigid."""
    started = approved.c.ok("run_placer", session=approved.sid, mode="improve")
    assert started["patterns_held"] == ["pattern:adc", "pattern:outs"]  # known before the job ends
    job = started["job"]
    out = approved.c.ok("get_job", job=job, wait_s=60)
    while out["status"] in ("queued", "running"):
        out = approved.c.ok("get_job", job=job, wait_s=60)
    assert out["status"] == "done", out
    assert out["result"]["patterns_held"] == ["pattern:adc", "pattern:outs"]
    report = approved.c.ok("get_lint_report", session=approved.sid, rule=["SYM-CHANNEL"])
    assert report["violations"] == []
