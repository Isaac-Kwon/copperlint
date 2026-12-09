"""The plan check before proposing: per group numbers, likely splits, lone and deep groups, parts tied
elsewhere, dependents apart from their master, unassigned parts; warnings only; deterministic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from copperlint.intent.assembly import author as au
from copperlint.intent.assembly import graph as ng
from copperlint.intent.assembly import model
from copperlint.intent.assembly import plancheck as pc
from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import propose_plan
from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.solver.place.geom import outline_box

from .boards import build, cap, hole, ic, part, res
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
    # U2 is the only IC of its leaf and tied to its sibling leaf: the leaf is built around it, not a
    # warning; U3 is pulled by a group under another parent: a warning
    assert w["misplaced"] == ["U3->core 1.0>0.0"]
    assert out["totals"]["misplaced_not_warned"] == {"sibling": 1}
    assert len(w["apart"]) == 1 and w["apart"][0].startswith("C1->")
    assert _rows(out)["wrong"]["apart"] == w["apart"]
    assert _rows(out)["wrong"]["flags"] == ["lone", "deep"]


def test_low_confidence_dependents_are_only_counted() -> None:
    spec = SPEC.replace("R1, R2, D1]", "R2, D1]").replace("[U2, C2]", "[U2, C2, R1]")
    out = _check(spec)
    assert not any(x.startswith("R1->") for x in _warn(out).get("apart", []))
    assert out["totals"]["apart_low"] == 1


def test_size_flags_follow_how_the_runner_builds_a_plan() -> None:
    parts = [*mcu_board(), *(cap(f"C{10 + i}", "+3V3") for i in range(DEFAULT.split_start_parts))]
    many = ", ".join(f"C{10 + i}" for i in range(DEFAULT.split_start_parts))
    spec = SPEC.replace("[U2, C2]", f"[U2, C2, {many}]")
    rows = _rows(_check(spec, parts))
    assert f"parts>{DEFAULT.split_start_parts}" in rows["io"]["flags"]
    assert "parts>12" not in rows["core"].get("flags", [])
    tiny = (0, 0, 1_000_000, 1_000_000)  # a 1 mm board: every root of two parts or more is too wide
    out = _check(SPEC, box=tiny)
    rows = _rows(out)
    # only a root is placed on the board as one body; a nested group is staged inside its root's body
    assert "wide" in rows["mcu"]["flags"] and "w_mm" in rows["mcu"]
    assert "wide" not in rows["core"].get("flags", []) and "w_mm" not in rows["core"]
    assert rows["core"]["pct"] > 100
    assert _warn(out)["wide_root"] == ["mcu", "other"]
    lim = out["limits"]
    assert (lim["leaf_parts"], lim["wide_share"], lim["deep"], lim["misplaced_min"]) == (12, 0.5, 4, 1.0)
    assert lim["wide_mm"] == 0.5 and out["board"]["w_mm"] == 1.0 and "outline" in out["board"]["from"]


def test_a_block_with_more_own_parts_than_the_proposer_keeps_is_flagged() -> None:
    most = DEFAULT.split_start_parts * 2
    extra = [res(f"R{10 + i}", f"N{i}", f"M{i}") for i in range(most + 1)]

    def spec(n: int) -> str:
        names = ", ".join(f"R{10 + i}" for i in range(n))
        return SPEC.replace("  - id: mcu\n", f"  - id: mcu\n    members: [{names}]\n")

    out = _check(spec(most + 1), [*mcu_board(), *extra])
    rows = _rows(out)
    assert rows["mcu"]["n"] == most + 1 and rows["mcu"]["flags"] == [f"own>{most}"]
    assert _warn(out)["big_block"] == ["mcu"] and out["limits"]["block_own_parts"] == most
    out = _check(spec(most), [*mcu_board(), *extra[:most]])
    assert "flags" not in _rows(out)["mcu"] and "big_block" not in _warn(out)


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


# ---- hostile or malformed specs: never an exception, always a report ------------------------------------


@pytest.mark.parametrize(
    "spec",
    [
        {"groups": [{"id": "g", "members": 5}]},
        {"groups": [{"id": "g", "members": ["Q999"], "children": 7}]},
        {"groups": 5},
        {"groups": [{"id": "g", "members": ["Q999"]}], "regions": 5},
        {"groups": [{"id": "g", "members": ["Q999"]}], "unassigned_ok": 7},
        {"groups": [{"id": "g", "members": ["Q999"], "region": ["x"]}]},
        {
            "groups": [{"id": "g", "members": ["U1"], "region": "r"}],
            "regions": [{"id": "r", "polygon_mm": "abc"}],
        },
        {
            "groups": [{"id": "g", "members": ["Q9"], "region": "r"}],
            "regions": [{"id": "r", "polygon_mm": "abc"}],
        },
        {
            "groups": [{"id": "g", "members": ["Q9"], "region": "r"}],
            "regions": [{"id": "r", "polygon_mm": [[0, 0], [float("inf"), 0], [0, 1]]}],
        },
        {
            "groups": [{"id": "g", "members": ["Q9"], "region": "r"}],
            "regions": [{"id": "r", "edge_band": {"edge": "N", "depth_mm": "x"}}],
        },
        {"groups": [{"id": "bad id!", "members": ["U1", "Q9"]}, {"id": 5, "members": ["U2"]}]},
        "a: &x [1, 2]\nb: *x\n",
        "[" * 200 + "]" * 200,
    ],
)
def test_malformed_specs_give_a_report_not_an_exception(spec: Any) -> None:
    out = _check(spec, box=(0, 0, 50_000_000, 50_000_000))
    assert out["spec_errors_n"] >= 1
    json.dumps(out)


def test_lenient_ids_are_valid_and_unique() -> None:
    out = _check({"groups": [{"id": "bad id!", "members": ["U1", "Q9"]}, {"id": 5, "members": ["U2"]}]})
    ids = [r["id"] for r in out["groups"]]
    assert len(ids) == len(set(ids)) == 2 and all(" " not in i for i in ids)


def test_region_area_refuses_bad_shapes() -> None:
    box = (0, 0, 10_000_000, 10_000_000)
    for r in (
        5,
        {"polygon_mm": "abc"},
        {"polygon_mm": [[0, 0], [float("nan"), 0], [0, 1]]},
        {"polygon_mm": [[0, 0], [1, 0]]},
        {"polygon_mm": [[0, 0], [1, "x"], [0, 1]]},
        {"edge_band": {"edge": "N", "depth_mm": "x"}},
        {"edge_band": {"edge": "Q", "depth_mm": 2}},
        {"edge_band": {"edge": "N", "depth_mm": float("inf")}},
    ):
        assert pc._region_area(r, box) is None, r  # pyright: ignore[reportPrivateUsage]
    assert pc._region_area({"polygon_mm": [[0, 0], [2, 0], [2, 3], [0, 3]]}, box) == 6 * 10**12  # pyright: ignore[reportPrivateUsage]
    assert pc._region_area({"edge_band": {"edge": "W", "depth_mm": 2}}, box) == 2_000_000 * 10_000_000  # pyright: ignore[reportPrivateUsage]


def test_a_spec_past_the_limits_gives_its_errors_only() -> None:
    many = {"groups": [{"id": f"g{i}", "members": []} for i in range(3000)]}
    assert len(json.dumps(many)) < 262_144
    out = _check(many)  # read as far as the limits go, the errors counted and the stop said
    assert len(out["groups"]) <= au.MAX_GROUPS and out["spec_errors_n"] >= 1
    assert "stopped" in out["spec_errors_stopped"]
    huge = {"groups": [{} for _ in range(100_000)]}
    out = _check(huge)
    assert out["groups"] == [] and "larger than" in out["spec_errors"][0]["message"]
    deep: Any = {"id": "d0", "members": ["U1"]}
    for i in range(1, 40):
        deep = {"id": f"d{i}", "children": [deep]}
    out = _check({"groups": [deep, {"id": "x", "members": ["Q9"]}]})
    assert out["spec_errors_n"] >= 1 and out["totals"]["max_depth"] == model.MAX_DEPTH + 1


def test_unassigned_counts_mechanical_parts_and_loose_pairs_cut_nothing() -> None:
    parts = [*mcu_board(), hole("MH1")]
    out = _check({"groups": [{"id": "g", "members": ["U3"]}]}, parts)
    assert "MH1" in out["unassigned"]
    static, facts, doc = build(parts)
    g = ng.build_graph(static, facts, doc, DEFAULT)
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec={"groups": [{"id": "g", "members": ["U3"]}]})
    out = pc.check_plan(g, static, DEFAULT, plan)
    u3 = next(i for i, fp in enumerate(static.footprints) if fp.ref == "U3")
    touching = sum(w for (a, b), w in g.edges.items() if u3 in (a, b))
    assert out["totals"]["cut_leaf"] == ng.w_out(touching) == out["totals"]["cut_root"]


TWO = """
groups:
  - id: a
    children:
      - {id: a1, members: [U1, C3, C4, Y1]}
  - id: b
    children:
      - {id: b1, members: [U2, C2, R1]}
"""


def test_misplaced_is_split_by_cause_and_can_be_acknowledged() -> None:
    out = _check(TWO)
    assert any(x.startswith("U2->a1 2.0>") for x in _warn(out)["misplaced"])  # a real one, across roots
    acked = TWO.replace("[U2, C2, R1]", "[{ref: U2, reason: the bus buffer sits by the connector}, C2, R1]")
    out = _check(acked)
    assert not any(x.startswith("U2->") for x in _warn(out)["misplaced"])
    assert out["totals"]["misplaced_not_warned"]["acknowledged"] == 1
    noted = TWO.replace(
        "members: [U2, C2, R1]", "note: 'ack: U2 stays here (spec 4.2)', members: [U2, C2, R1]"
    )
    assert _check(noted)["totals"]["misplaced_not_warned"] == {"acknowledged": 1}
    for note in ("U2 stays here (spec 4.2)", "ack: U2", "ack: U2, R1"):  # no ack line, or no reason
        named = TWO.replace("members: [U2, C2, R1]", f"note: '{note}', members: [U2, C2, R1]")
        assert _check(named)["totals"]["misplaced_not_warned"] == {}, note


def test_mirror_twins_and_shared_parts_are_not_warned() -> None:
    twins = [
        ic("U1", ["+3V3"], ["A1"]),
        ic("U2", ["+3V3"], ["A2"]),
        part(
            "D1",
            "Diode_SMD:SOT-23",
            [("1", "A1", None, None), ("2", "OKA", None, None), ("3", "OKB", None, None)],
            value="BAT54A",
        ),
        part(
            "D2",
            "Diode_SMD:SOT-23",
            [("1", "A2", None, None), ("2", "OKA", None, None), ("3", "OKB", None, None)],
            value="BAT54A",
        ),
    ]
    spec = {"groups": [{"id": "c1", "members": ["U1", "D1"]}, {"id": "c2", "members": ["U2", "D2"]}]}
    out = _check(spec, twins)
    assert out["totals"]["misplaced_not_warned"] == {"mirror": 2} and "misplaced" not in _warn(out)
    shared = [
        ic("U1", ["+3V3"], ["S1", "T1"]),
        ic("U2", ["+3V3"], ["S2", "T2"]),
        ic("U3", ["+3V3"], ["S1", "T1", "S2", "T2", "S3"]),
        ic("U4", ["+3V3"], ["S3"]),
    ]
    spec = {
        "groups": [
            {"id": "x", "members": ["U1"]},
            {"id": "y", "members": ["U2"]},
            {"id": "z", "members": ["U3", "U4"]},
        ]
    }
    out = _check(spec, shared)
    assert out["totals"]["misplaced_not_warned"] == {"shared": 1}  # U3 serves both x and y, and U4
    assert _warn(out)["misplaced"] == ["U1->z 2.0>0.0", "U2->z 2.0>0.0"]


def test_notes_collect_assumptions_questions_and_changes() -> None:
    spec = {
        "groups": [
            {
                "id": "g",
                "members": ["U1"],
                "note": "assume: the edge connector is on the north edge; ask: BNC order?\n"
                "change: add a 100n decap on U3 VDD",
            }
        ]
    }
    notes = _check(spec)["notes"]
    assert notes["assume"]["first"] == ["g: the edge connector is on the north edge"]
    assert notes["ask"]["first"] == ["g: BNC order?"] and notes["change"]["n"] == 1


def test_block_view_sums_the_graph_per_group() -> None:
    static, facts, doc = build(mcu_board())
    g = ng.build_graph(static, facts, doc, DEFAULT)
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=TWO, fill=False)
    view = pc.block_view(g, static, plan)
    assert view["rows"][0]["a"] == "a1" and view["rows"][0]["b"] == "b1" and view["rows"][0]["w"] >= 2.0
    assert view["head"]["roots"][0]["a"] == "a" and view["head"]["roots"][0]["b"] == "b"
    assert view["head"]["unassigned"] == len(static.footprints) - 7


def test_block_view_counts_unassigned_as_the_check_and_names_spec_errors() -> None:
    static, facts, doc = build(mcu_board())
    g = ng.build_graph(static, facts, doc, DEFAULT)
    spec = TWO + "unassigned_ok: [J1]\n"
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=spec, fill=False)
    view = pc.block_view(g, static, plan)
    check = pc.check_plan(g, static, DEFAULT, plan)
    assert view["head"]["unassigned"] == check["totals"]["unassigned"] == len(static.footprints) - 8
    assert "spec_errors_n" not in view["head"]
    bad = pc.read_plan(static, facts, doc, DEFAULT, spec=TWO.replace("R1]", "R1, Q999]"), fill=False)
    head = pc.block_view(g, static, bad)["head"]
    assert head["spec_errors_n"] == 1 and head["spec_errors"][0]["code"] == "unknown_component"


def test_a_cause_needs_a_tie_to_the_own_group() -> None:
    parts = [
        ic("U1", ["+3V3"], ["A", "B"]),
        ic("U2", ["+3V3"], ["A", "B", "C"]),
        ic("U5", ["+3V3"], ["C"]),
        ic("U9", ["+3V3"], ["Z"]),
    ]
    spec: dict[str, Any] = {
        "groups": [
            {
                "id": "p",
                "children": [{"id": "s1", "members": ["U1", "U9"]}, {"id": "s2", "members": ["U2", "U5"]}],
            }
        ]
    }
    out = _check(spec, parts)
    # U2 (tied to U5 in its own leaf) is a sibling case; U1 shares its leaf with an IC it has no tie to,
    # so it is tied to nothing there: a warning, sibling or not
    assert out["totals"]["misplaced_not_warned"] == {"sibling": 1}
    assert _warn(out)["misplaced"] == ["U1->s2 2.0>0.0"]


def test_the_only_ic_of_a_leaf_is_not_misplaced_toward_a_sibling_but_is_toward_a_stranger() -> None:
    parts = [ic("U1", ["+3V3"], ["A", "B"]), ic("U2", ["+3V3"], ["A", "B", "C"]), ic("U5", ["+3V3"], ["C"])]
    sib = {
        "groups": [
            {"id": "p", "children": [{"id": "s1", "members": ["U1"]}, {"id": "s2", "members": ["U2", "U5"]}]}
        ]
    }
    out = _check(sib, parts)
    assert "misplaced" not in _warn(out)
    assert out["totals"]["misplaced_not_warned"] == {"sibling": 2}
    assert any(x.startswith("U1->s2") and x.endswith("sibling") for x in _rows(out)["s1"]["misplaced_ok"])
    apart = {  # the same leaf under another parent: a real misplacement, still warned
        "groups": [
            {"id": "p", "children": [{"id": "s1", "members": ["U1"]}]},
            {"id": "q", "children": [{"id": "s2", "members": ["U2", "U5"]}]},
        ]
    }
    assert "U1->s2 2.0>0.0" in _warn(_check(apart, parts))["misplaced"]
