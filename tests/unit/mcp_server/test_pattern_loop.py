"""The layout pattern loop on the multi-channel test board with MCP tools only, on an offline session:
detector suggestions, accept, the planner's own additions, a person's approval outside MCP, preview, apply
and a report without pattern findings."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pattern_board_builder import MIRROR_AXIS_MM, PITCH_MM, board_text, intent
from test_planner_tools import Ctx, intent_doc, make_ctx

from copperlint.cli import main

PATTERN_RULES = [
    "SYM-CHANNEL",
    "PAT-GRID",
    "PAT-BLOCK",
    "PAT-ORDER",
    "CHAIN-HOP",
    "BANK-CROSS",
    "EDGE-PITCH",
    "FLOW",
]
SUGGESTED = ["pat_array_U1", "pat_bank_U0_RB1", "pat_chain_U1", "pat_mirror_U9"]


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[Ctx]:
    """The ``reference`` placement: channel 1, the controller, the bank and mirror leg A are placed."""
    yield from make_ctx(tmp_path, board_text(placement="reference"))


def _violations(x: Ctx) -> list[dict[str, Any]]:
    """Every finding of the pattern rules (the report is paged)."""
    out: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        extra = {"cursor": cursor} if cursor else {}
        page = x.c.ok("get_lint_report", session=x.sid, rule=PATTERN_RULES, **extra)
        out += page["violations"]
        cursor = page["page"]["next_cursor"]
        if not cursor:
            return out


def _wait_for_findings(x: Ctx) -> list[dict[str, Any]]:
    """The session polls the intent file, so an approval written by another process shows shortly after."""
    deadline = time.monotonic() + 30
    while not (found := _violations(x)) and time.monotonic() < deadline:
        time.sleep(0.2)
    return found


def _call(entry: str) -> dict[str, Any]:
    return {"tool": "apply_pattern", "args": {"entry": entry}}


def test_suggest_accept_approve_apply_and_report(ctx: Ctx) -> None:
    suggestions = ctx.c.ok(
        "get_planner_context", session=ctx.sid, kind="suggestions", sections=["layout_patterns"]
    )
    refs = [row["ref"] for row in suggestions["items"]]
    assert refs == [f"layout_patterns/{name}" for name in SUGGESTED]
    assert not _violations(ctx)  # nothing is judged before an entry is approved

    accepted = ctx.c.ok("propose_intent", session=ctx.sid, accept=refs)
    assert [r["state"] for r in accepted["results"]] == ["proposed"] * 4

    # What the netlist cannot say, the planner adds: the array's lattice (no rail gives a pitch) and the
    # mirror axis (the copy is not placed yet).
    entries = {e["id"]: e for e in intent_doc(ctx)["layout_patterns"]}
    assert "lattice" not in entries["pat_array_U1"]
    additions = {
        "pat_array_U1": {"lattice": {"pitch_mm": [0, PITCH_MM]}},
        "pat_mirror_U9": {"axis_mm": MIRROR_AXIS_MM},
    }
    replaced = ctx.c.ok(
        "propose_intent",
        session=ctx.sid,
        entries=[
            {
                "section": "layout_patterns",
                "entry": {
                    **{k: v for k, v in entries[eid].items() if k not in ("status", "provenance", "bound")},
                    **fields,
                    "note": "assume: pitch and axis as the reference channel is meant to repeat",
                },
            }
            for eid, fields in additions.items()
        ],
    )
    assert [r["state"] for r in replaced["results"]] == ["proposed", "proposed"], replaced

    # a preview of a proposed entry works and changes nothing; applying it is refused
    state = ctx.c.ok("get_board_summary", session=ctx.sid)["state_hash"]
    dry = ctx.c.ok("apply_actions", session=ctx.sid, actions=[_call("pat_array_U1")], dry_run=True)
    assert dry["refused"] is None and dry["resolved"][0]["pattern"]["moved"] == 28
    ctx.c.err("apply_actions", "pattern_not_approved", session=ctx.sid, actions=[_call("pat_array_U1")])
    assert ctx.c.ok("get_board_summary", session=ctx.sid)["state_hash"] == state

    # approval is a person's act, outside MCP
    args = ["intent", "approve", "--board", str(ctx.board), "--all-proposed"]
    assert main([*args, "--by", "Jane Doe"]) == 0
    assert {e["status"] for e in intent_doc(ctx)["layout_patterns"]} == {"approved"}
    assert _wait_for_findings(ctx)

    board_bytes = ctx.board.read_bytes()
    for entry, moved in (("pat_array_U1", 28), ("pat_mirror_U9", 4), ("pat_bank_U0_RB1", 0)):
        preview = ctx.c.ok("apply_actions", session=ctx.sid, actions=[_call(entry)], dry_run=True)
        assert preview["refused"] is None and preview["resolved"][0]["pattern"]["moved"] == moved
        out = ctx.c.ok("apply_actions", session=ctx.sid, actions=[_call(entry)])
        block = out["resolved"][0]["pattern"]
        assert (block["moved"], block["skipped"]) == (moved, []), entry
    assert _violations(ctx) == []
    assert ctx.board.read_bytes() == board_bytes  # offline: the board file is never written


def _pair(links: slice) -> list[dict[str, Any]]:
    """The test board's array and its chain, which name each other; ``links`` selects the chain's links."""
    entries = {e["id"]: e for e in intent(approved=False)["layout_patterns"]}
    entries["adc_chain"]["links"] = entries["adc_chain"]["links"][links]
    return [
        {
            "section": "layout_patterns",
            "entry": {k: v for k, v in entries[eid].items() if k not in ("status", "provenance")},
        }
        for eid in ("adc", "adc_chain")
    ]


def test_entries_that_name_each_other_are_judged_together(ctx: Ctx) -> None:
    # a chain that does not cover the array is refused, and then so is the array that names it
    bad = ctx.c.ok("propose_intent", session=ctx.sid, entries=_pair(slice(1, None)))
    assert [r["state"] for r in bad["results"]] == ["refused", "refused"], bad
    assert not bad["written"] and not ctx.intent.exists()
    good = ctx.c.ok("propose_intent", session=ctx.sid, entries=_pair(slice(None)))
    assert [r["state"] for r in good["results"]] == ["proposed", "proposed"], good
    assert [e["id"] for e in intent_doc(ctx)["layout_patterns"]] == ["adc", "adc_chain"]


def test_a_refused_array_takes_the_entries_that_name_it_along(ctx: Ctx) -> None:
    # the chain comes first and waits; the array then passes on its own, until the chain is refused
    out = ctx.c.ok("propose_intent", session=ctx.sid, entries=_pair(slice(1, None))[::-1])
    assert [r["state"] for r in out["results"]] == ["refused", "refused"], out
    assert not out["written"] and not ctx.intent.exists()


def test_a_refused_replacement_leaves_the_file_as_it_was(ctx: Ctx) -> None:
    ctx.c.ok("propose_intent", session=ctx.sid, entries=_pair(slice(None)))
    before = ctx.intent.read_bytes()
    # the replaced array, first in the file, names a new chain that does not cover it
    array, chain = _pair(slice(1, None))
    array["entry"]["order_from"] = {"chain": "other_chain"}
    chain["entry"]["id"] = "other_chain"
    out = ctx.c.ok("propose_intent", session=ctx.sid, entries=[array, chain])
    assert [r["state"] for r in out["results"]] == ["refused", "refused"], out
    assert not out["written"] and ctx.intent.read_bytes() == before
