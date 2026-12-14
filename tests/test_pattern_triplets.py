"""Entry, generator and rule together for every tier-1 pattern kind, through the ``apply_pattern`` action.

From the ``reference`` placement of the synthetic board (and from a disturbed one where the reference
placement already satisfies the kind), applying an entry leaves no finding of its paired rules and no more
HARD findings than before; locked parts stay and are reported. The same input gives the same bytes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pattern_board_builder import CHANNEL_ROLES, board_text, intent, tokens

from copperlint.core.model import Placement, Side
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset, lint, load_fab, load_intent
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.registry import REGISTRY
from copperlint.solver.actions import resolve_actions
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.patterns import base

BOARD = parse_board(board_text(placement="reference"))
STATIC = BOARD.static
ROWS = {name: STATIC.index[path] for name, path in tokens().items()}
DOC = load_intent(intent(approved=True))

TABLE_RULES = ("SYM-CHANNEL", "PAT-GRID", "PAT-BLOCK", "PAT-ORDER")
# kind -> (entry, paired rules)
KINDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "array": ("adc", TABLE_RULES),
    "mirror": ("outs", TABLE_RULES),
    "chain": ("adc_chain", ("CHAIN-HOP",)),
    "flow": ("ain1_flow", ("FLOW",)),
    "bank": ("ctl_bank", ("BANK-CROSS",)),
    "edge_rail": ("jacks", ("EDGE-PITCH",)),
}


def standalone_chain() -> dict[str, Any]:
    """The test intent with the chain on its own lattice (the fixture's chain is tied to the array)."""
    doc = intent(approved=True)
    chain = next(e for e in doc["layout_patterns"] if e["id"] == "adc_chain")
    del chain["array"]
    chain["lattice"] = {"pitch_mm": [0, 7.5]}
    return load_intent(doc)


def evaluator(placement: Placement, doc: dict[str, Any] = DOC) -> Evaluator:
    return Evaluator(STATIC, placement, BOARD.routing, doc, load_fab(None), default_ruleset(), {})


def apply(placement: Placement, entry: str, doc: dict[str, Any] = DOC) -> tuple[dict[str, Any], Placement]:
    """The ``apply_pattern`` action on ``placement``: its result block and the placement after it."""
    ev = evaluator(placement, doc)
    before = ev.hard_count
    res = resolve_actions(ev, [{"tool": "apply_pattern", "args": {"entry": entry}}])
    assert res.ok, res.results[0].error
    block = res.results[0].pattern
    assert block is not None
    assert ev.hard_count <= before
    return dict(block), ev.placement


def findings(
    placement: Placement, entry: str, rules: tuple[str, ...], doc: dict[str, Any] = DOC
) -> list[Violation]:
    out: list[Violation] = []
    for rule_id in rules:
        ctx = RuleContext(rule_id, 1.0, {})
        found = REGISTRY.get(rule_id).violations(STATIC, placement, BOARD.routing, doc, ctx)
        out += [v for v in found if v.extra.get("entry") == entry]
    return out


def refs(found: list[Violation]) -> set[str]:
    """The reference of the offending part of every finding."""
    return {STATIC.footprints[STATIC.index[v.ids[0]]].ref for v in found}


def ref(name: str) -> str:
    return STATIC.footprints[ROWS[name]].ref


def names(v: Violation, name: str) -> bool:
    return ref(name) in {STATIC.footprints[STATIC.index[i]].ref for i in v.ids}


def skipped(block: dict[str, Any]) -> list[tuple[str, str]]:
    return sorted((s["ref"], s["reason"]) for s in block["skipped"])


def lock(placement: Placement, name: str) -> Placement:
    flags = np.array(placement.locked)
    flags[ROWS[name]] = True
    return replace(placement, locked=flags)


def shifted(placement: Placement, name: str, dx: int, dy: int) -> Placement:
    row = ROWS[name]
    return placement.with_pose(row, x=int(placement.x[row]) + dx, y=int(placement.y[row]) + dy)


def disturbed(kind: str) -> Placement:
    """A start where the paired rule of ``kind`` has findings."""
    p = BOARD.placement
    if kind == "bank":
        a, b = ROWS["RB2"], ROWS["RB5"]
        return p.with_pose(a, x=int(p.x[b]), y=int(p.y[b])).with_pose(b, x=int(p.x[a]), y=int(p.y[a]))
    if kind == "edge_rail":
        return shifted(p, "J3", 0, 500_000)
    if kind == "flow":  # the series resistor behind the connector
        ox, oy = STATIC.origin
        return p.with_pose(ROWS["CH1/R"], x=1_500_000 - ox, y=16_000_000 - oy)
    return p


@pytest.mark.parametrize("kind", ["array", "mirror", "bank", "edge_rail", "flow"])
def test_apply_from_the_reference_placement_leaves_no_finding(kind: str) -> None:
    entry, rules = KINDS[kind]
    _, after = apply(BOARD.placement, entry)
    assert findings(after, entry, rules) == []


def test_apply_of_a_standalone_chain_leaves_no_finding() -> None:
    doc = standalone_chain()
    assert findings(BOARD.placement, "adc_chain", ("CHAIN-HOP",), doc)
    block, after = apply(BOARD.placement, "adc_chain", doc)
    assert block["moved"] == 7
    assert findings(after, "adc_chain", ("CHAIN-HOP",), doc) == []


def test_a_chain_tied_to_an_array_is_placed_by_the_array() -> None:
    block, same = apply(BOARD.placement, "adc_chain")
    assert block["moved"] == 0 and "adc" in block["notes"][0]
    assert findings(same, "adc_chain", ("CHAIN-HOP",))
    _, after = apply(BOARD.placement, "adc")
    assert findings(after, "adc_chain", ("CHAIN-HOP",)) == []


@pytest.mark.parametrize("kind", ["bank", "edge_rail", "flow"])
def test_apply_repairs_a_disturbed_placement(kind: str) -> None:
    entry, rules = KINDS[kind]
    start = disturbed(kind)
    assert findings(start, entry, rules)
    block, after = apply(start, entry)
    assert block["moved"] > 0
    assert findings(after, entry, rules) == []


def test_every_kind_in_turn_ends_without_hard_findings() -> None:
    p = BOARD.placement
    for entry in ("adc", "outs", "adc_chain", "jacks", "ctl_bank"):
        block, p = apply(p, entry)
        assert block["skipped"] == []
    assert evaluator(p).hard_count == 0
    for entry, rules in KINDS.values():
        assert findings(p, entry, rules) == []


def test_flow_after_the_array_skips_the_part_that_has_no_room() -> None:
    """The flow generator compacts its stages to ``gap_mm``; on channel 1 the IC's target is on its decap."""
    _, p = apply(BOARD.placement, "adc")
    block, after = apply(p, "ain1_flow")
    assert skipped(block) == [(ref("CH1/U"), "hard_conflict")]
    assert findings(after, "ain1_flow", ("FLOW",)) == []
    # channel 1 is the array's reference, so compacting it leaves the copies behind until the array is
    # applied again
    assert findings(after, "adc", ("SYM-CHANNEL",))
    _, again = apply(after, "adc")
    assert findings(again, "adc", ("SYM-CHANNEL",)) == []


@pytest.mark.parametrize(
    ("entry", "rules", "name", "doc"),
    [
        ("adc", TABLE_RULES, "CH3/C1", DOC),
        ("outs", TABLE_RULES, "B/RIN", DOC),
        ("adc_chain", ("CHAIN-HOP",), "CH3/U", standalone_chain()),
    ],
    ids=["array", "mirror", "chain"],
)
def test_a_locked_part_stays_and_only_it_is_reported(
    entry: str, rules: tuple[str, ...], name: str, doc: dict[str, Any]
) -> None:
    start = lock(BOARD.placement, name)
    block, after = apply(start, entry, doc)
    row = ROWS[name]
    assert skipped(block) == [(ref(name), "locked")]
    assert (int(after.x[row]), int(after.y[row])) == (int(start.x[row]), int(start.y[row]))
    if entry == "adc":
        # the locked part is parked off the board, so its channel's box reaches the others (PAT-BLOCK)
        found = findings(after, entry, ("SYM-CHANNEL",), doc)
        assert refs(found) == {ref(name)}
        assert findings(after, entry, ("PAT-GRID", "PAT-ORDER"), doc) == []
    else:
        found = findings(after, entry, rules, doc)
        assert found and all(names(v, name) for v in found)


@pytest.mark.parametrize(("kind", "name"), [("bank", "RB3"), ("edge_rail", "J3"), ("flow", "CH1/C1")])
def test_a_locked_part_of_a_disturbed_entry_stays(kind: str, name: str) -> None:
    entry, rules = KINDS[kind]
    start = lock(disturbed(kind), name)
    block, after = apply(start, entry)
    row = ROWS[name]
    assert (ref(name), "locked") in skipped(block)
    assert (int(after.x[row]), int(after.y[row])) == (int(start.x[row]), int(start.y[row]))
    # a part locked where it breaks the pattern is all that is left to report
    assert all(names(v, name) for v in findings(after, entry, rules))


def test_a_locked_lead_gets_its_channel_built_about_it() -> None:
    ox, oy = STATIC.origin
    lead = ROWS["CH3/U"]
    at = (23_500_000 - ox, 25_000_000 - oy)  # half a millimetre off its lattice site
    start = lock(BOARD.placement.with_pose(lead, x=at[0], y=at[1]), "CH3/U")
    block, after = apply(start, "adc")
    assert skipped(block) == [(ref("CH3/U"), "locked_lead")]
    assert (int(after.x[lead]), int(after.y[lead])) == at
    assert findings(after, "adc", ("SYM-CHANNEL",)) == []
    assert {(v.rule, v.extra["channel"]) for v in findings(after, "adc", TABLE_RULES)} == {
        ("PAT-GRID", "CH3")
    }


# ---- apply_pattern never flips a side -----------------------------------------------------------------


def test_a_member_on_the_other_side_stays_and_is_reported() -> None:
    row = ROWS["CH2/R"]
    start = BOARD.placement.with_pose(row, side=Side.BOTTOM)
    block, after = apply(start, "adc")
    assert skipped(block) == [(ref("CH2/R"), "side_mismatch")]
    assert int(after.side[row]) == int(start.side[row])
    found = findings(after, "adc", ("SYM-CHANNEL",))
    assert [v.extra["check"] for v in found] == ["side"]
    assert [a.tool for a in REGISTRY.get("SYM-CHANNEL").fix_actions(found[0])] == ["flip"]


def test_a_lead_on_the_other_side_does_not_split_its_channel() -> None:
    ox, oy = STATIC.origin
    lead = ROWS["CH2/U"]
    start = BOARD.placement.with_pose(lead, x=75_000_000 - ox, y=55_000_000 - oy, side=Side.BOTTOM)
    block, after = apply(start, "adc")
    assert (ref("CH2/U"), "side_mismatch") in skipped(block)
    assert (int(after.x[lead]), int(after.y[lead])) == (75_000_000 - ox, 55_000_000 - oy)
    for role in CHANNEL_ROLES[1:]:
        row = ROWS[f"CH2/{role}"]
        # the reference channel's members are within 13 mm of its lead
        assert abs(int(after.x[row]) - int(after.x[lead])) <= 13_000_000, role
        assert abs(int(after.y[row]) - int(after.y[lead])) <= 2_000_000, role


# ---- an array without a lattice -----------------------------------------------------------------------


def test_an_array_without_a_lattice_is_linted_but_not_generated() -> None:
    """The detector leaves the lattice out when no rail gives a pitch: SYM-CHANNEL still judges such an
    entry, but offers no ``apply_pattern``, and applying it says what is missing."""
    doc = intent(approved=True)
    del doc["layout_patterns"][0]["lattice"]
    doc = load_intent(doc)
    found = findings(BOARD.placement, "adc", ("SYM-CHANNEL",), doc)
    assert found
    rule = REGISTRY.get("SYM-CHANNEL")
    assert all(a.tool != "apply_pattern" for v in found for a in rule.fix_actions(v))
    res = resolve_actions(
        evaluator(BOARD.placement, doc), [{"tool": "apply_pattern", "args": {"entry": "adc"}}]
    )
    assert res.results[0].error is not None and res.results[0].error.code == "pattern_no_lattice"


# ---- determinism ---------------------------------------------------------------------------------------


def _bytes() -> str:
    """Proposals, action lists and lint report bodies of every kind, as one string."""
    out: list[Any] = []
    for entry, _ in KINDS.values():
        for placement in (BOARD.placement, disturbed("flow")):
            proposal = base.generate(STATIC, placement, DOC, entry, {})
            proposal = base.screen(evaluator(placement), proposal)
            out.append([repr(proposal), base.to_actions(STATIC, proposal)])
    out.append(
        lint(STATIC, BOARD.placement, BOARD.routing, DOC, load_fab(None), default_ruleset(), facts={})["body"]
    )
    return json.dumps(out, sort_keys=True)


def test_two_runs_give_the_same_bytes() -> None:
    assert _bytes() == _bytes()


def test_other_processes_and_hash_seeds_give_the_same_bytes() -> None:
    tests = Path(__file__).parent
    code = "import sys, test_pattern_triplets as t; sys.stdout.write(t._bytes())"
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(tests)}
        run = subprocess.run(
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True, timeout=300
        )
        assert run.stdout == _bytes()
