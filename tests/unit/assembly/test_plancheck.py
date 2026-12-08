"""The plan check before proposing: per group numbers, likely splits, lone and deep groups, parts tied
elsewhere, dependents apart from their master, unassigned parts; warnings only; deterministic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from copperlint.intent.assembly import graph as ng
from copperlint.intent.assembly import plancheck as pc
from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import propose_plan
from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.solver.place.geom import outline_box

from .boards import build, cap
from .test_graph import FIXTURES, mcu_board

SPEC = """
order: [mcu, other]
groups:
  - id: mcu
    children:
      - {id: core, seed: U1, members: [U1, Y1, C3, C4, R1, R2, D1]}
      - {id: io, members: [U2, C2]}
  - id: other
    children:
      - {id: lone, members: [U3]}
      - id: deep1
        children:
          - id: deep2
            children:
              - {id: wrong, members: [C1]}
"""


def _check(spec: Any, parts: Any = None, box: Any = None, fill: bool = False) -> dict[str, Any]:
    static, facts, doc = build(parts or mcu_board())
    g = ng.build_graph(static, facts, doc, DEFAULT)
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=spec, fill=fill)
    return pc.check_plan(g, static, DEFAULT, plan, box)


def _warn(out: dict[str, Any]) -> dict[str, list[str]]:
    return {w["code"]: w["first"] for w in out["warnings"]}


def _rows(out: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {r["id"]: r for r in out["groups"]}


def test_check_reports_groups_in_plan_order_with_numbers() -> None:
    out = _check(SPEC)
    assert out["schema"] == pc.SCHEMA
    ids = ["mcu", "core", "io", "other", "lone", "deep1", "deep2", "wrong"]
    assert [r["id"] for r in out["groups"]] == ids
    rows = _rows(out)
    assert rows["core"] == {**rows["core"], "d": 2, "n": 7, "all": 7}
    assert rows["mcu"]["n"] == 0 and rows["mcu"]["all"] == 9
    assert rows["mcu"]["in"] >= 2.0  # S1 and S2 between U1 and U2
    t = out["totals"]
    assert (t["groups"], t["leaves"], t["max_depth"]) == (8, 4, 4)
    assert out["deepest"][0] == "other > deep1 > deep2 > wrong"


def test_check_flags_lone_deep_unassigned_misplaced_and_apart() -> None:
    out = _check(SPEC)
    w = _warn(out)
    assert w["lone"] == ["lone", "wrong"]
    assert "wrong" in w["deep"]
    assert out["unassigned"] == ["J1"] and w["unassigned"] == ["J1"]
    assert any(x.startswith("U2->core 2.0>") for x in w["misplaced"])
    assert len(w["apart"]) == 1 and w["apart"][0].startswith("C1->")
    assert _rows(out)["wrong"]["apart"] == w["apart"]
    assert _rows(out)["wrong"]["flags"] == ["lone", "deep"]


def test_low_confidence_dependents_are_only_counted() -> None:
    spec = SPEC.replace("R1, R2, D1]", "R2, D1]").replace("[U2, C2]", "[U2, C2, R1]")
    out = _check(spec)
    assert not any(x.startswith("R1->") for x in _warn(out).get("apart", []))
    assert out["totals"]["apart_low"] == 1


def test_likely_splits_follow_the_proposer_and_runner_thresholds() -> None:
    parts = [*mcu_board(), *(cap(f"C{10 + i}", "+3V3") for i in range(DEFAULT.split_start_parts))]
    many = ", ".join(f"C{10 + i}" for i in range(DEFAULT.split_start_parts))
    spec = SPEC.replace("[U2, C2]", f"[U2, C2, {many}]")
    rows = _rows(_check(spec, parts))
    assert f"split:parts>{DEFAULT.split_start_parts}" in rows["io"]["flags"]
    assert "split:parts>12" not in rows["core"].get("flags", [])
    tiny = (0, 0, 1_000_000, 1_000_000)  # a 1 mm board: every group of two parts or more is too wide
    rows = _rows(_check(SPEC, box=tiny))
    assert "split:wide" in rows["core"]["flags"] and "split:wide" in rows["mcu"]["flags"]
    assert rows["core"]["pct"] > 100


def test_spec_errors_are_reported_and_the_rest_is_still_checked() -> None:
    out = _check(SPEC.replace("[U3]", "[U3, Q99]"))
    assert out["spec_errors_n"] >= 1 and "Q99" in json.dumps(out["spec_errors"])
    assert _rows(out)["lone"]["n"] == 1


def test_fill_is_applied_before_the_check() -> None:
    spec = """
groups:
  - id: blk
    members: [C1, C2, C3, C4, Y1, R1, R2, D1, J1, U3]
    children:
      - {id: u1, members: [U1]}
      - {id: u2, members: [U2]}
"""
    out = _check(spec, fill=True)
    assert out["filled"]["parts"] >= 3
    assert _rows(out)["u1"]["n"] > 1


def test_check_is_byte_identical_run_to_run() -> None:
    a = json.dumps(_check(SPEC, fill=True), sort_keys=True)
    b = json.dumps(_check(SPEC, fill=True), sort_keys=True)
    assert a == b


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.parent.name)
def test_check_of_a_proposed_plan_on_the_fixtures(path: Path) -> None:
    r = parse_board(path.read_text(encoding="utf-8"))
    facts = extract_facts(r.static, r.routing, {}, {})
    box = outline_box(r.placement.outline)
    doc = propose_plan(r.static, facts, {}, DEFAULT, box, board_file=path.name).doc
    g = ng.build_graph(r.static, facts, {}, DEFAULT)
    plan = pc.read_plan(r.static, facts, {}, DEFAULT, doc=doc)
    outs = [json.dumps(pc.check_plan(g, r.static, DEFAULT, plan, box)) for _ in range(2)]
    assert outs[0] == outs[1]
    out = json.loads(outs[0])
    assert out["totals"]["groups"] == len(doc["clusters"])
    assert out["totals"]["named"] + out["totals"]["unassigned"] <= len(r.static.footprints)
