"""Plan edits (propose_assembly ops): all-or-nothing, identity by key, review rules."""

from __future__ import annotations

import copy
from typing import Any

from copperlint.intent.assembly import model
from copperlint.intent.assembly.edits import MAX_OPS, apply_ops, diff
from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import propose_plan

from .boards import build, cap, clusters_by_seed, ic, res


def _setup() -> tuple[Any, Any, dict[str, Any]]:
    parts = [
        ic("U1", ["+3V3"], ["S"]),
        ic("U2", ["+3V3"], sheet="B"),
        cap("C1", "+3V3"),
        cap("C2", "+3V3", sheet="B"),
        res("R1", "S", "GND"),
        res("R2", "S", "GND"),
    ]
    static, facts, intent = build(parts)
    d = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    return static, intent, d.doc


def _ids(doc: dict[str, Any]) -> dict[str, str]:
    return {c["seed"]["ref"]: c["id"] for c in doc["clusters"] if c["seed"]}


def test_add_a_block_and_nest_leaves_under_it() -> None:
    static, intent, doc = _setup()
    ids = _ids(doc)
    ops = [
        {"op": "add", "id": "blk-analog", "kind": "block", "seed": "R1", "members": ["R1"]},
        {"op": "set_parent", "cluster": ids["U1"], "parent": "blk-analog"},
        {"op": "set_parent", "cluster": ids["U2"], "parent": "blk-analog"},
        {"op": "set", "cluster": "blk-analog", "fields": {"order": 5, "note": "analog"}},
    ]
    out, results = apply_ops(doc, ops, static, intent, "mcp:claude-code", at="2026-12-08T12:00:00Z")
    assert all(r["ok"] for r in results), results
    by = {c["id"]: c for c in out["clusters"]}
    assert by[ids["U1"]]["parent"] == "blk-analog"
    assert by["blk-analog"]["origin"] == "planner" and by["blk-analog"]["order"] == 5
    assert out["changed"] == {
        "by": "mcp:claude-code",
        "at": "2026-12-08T12:00:00Z",
        "tool": "propose_assembly",
    }
    assert out["plan_hash"] != doc["plan_hash"]
    assert diff(doc, out)["added"] == ["blk-analog"]
    model.validate(out)


def test_a_failing_op_changes_nothing() -> None:
    static, intent, doc = _setup()
    ids = _ids(doc)
    before = copy.deepcopy(doc)
    ops = [
        {"op": "set", "cluster": ids["U1"], "fields": {"order": 7}},
        {"op": "set_parent", "cluster": ids["U1"], "parent": ids["U1"]},  # a cycle
        {"op": "remove", "cluster": "nope"},
        {"op": "move_members", "members": ["Z9"], "to": None},
    ]
    out, results = apply_ops(doc, ops, static, intent, "mcp:claude-code")
    assert [r["ok"] for r in results] == [True, False, False, False]
    assert results[1]["error"]["code"] == "invalid_plan"
    assert results[2]["error"]["code"] == "unknown_cluster"
    assert results[3]["error"]["code"] == "unknown_component"
    assert out["plan_hash"] == before["plan_hash"]
    assert diff(before, out) == {"added": [], "removed": [], "changed": []}


def test_ambiguous_ref_is_named() -> None:
    static, intent, doc = _setup()
    from copperlint.core.model import BoardStatic, Footprint

    fps = [
        Footprint(
            **{
                **{f: getattr(fp, f) for f in fp.__dataclass_fields__},
                "ref": "C1" if fp.ref == "C2" else fp.ref,
            }
        )
        for fp in static.footprints
    ]
    dup = BoardStatic(tuple(fps), static.nets, static.stackup)
    _, results = apply_ops(doc, [{"op": "move_members", "members": ["C1"], "to": None}], dup, intent, "x")
    assert results[0]["error"]["code"] == "ambiguous_ref"


def test_move_members_and_remove_keep_parts_unique() -> None:
    static, intent, doc = _setup()
    ids = _ids(doc)
    out, results = apply_ops(
        doc,
        [
            {"op": "move_members", "members": ["C2"], "to": ids["U1"]},
            {"op": "move_members", "members": ["C1"], "to": None},
            {"op": "remove", "cluster": ids["U2"]},
        ],
        static,
        intent,
        "person",
    )
    assert all(r["ok"] for r in results), results
    by = clusters_by_seed(out)
    assert sorted(m["ref"] for m in by["U1"]["members"]) == ["C2", "U1"]
    keys = [m["id"] for c in out["clusters"] for m in c["members"]]
    assert len(keys) == len(set(keys)) and len(keys) == 2


def test_moving_a_seed_away_fails_validation() -> None:
    static, intent, doc = _setup()
    _, results = apply_ops(doc, [{"op": "move_members", "members": ["U1"], "to": None}], static, intent, "x")
    assert not results[0]["ok"] and results[0]["error"]["code"] == "invalid_plan"


def test_regions_params_reset_and_slack() -> None:
    static, intent, doc = _setup()
    ids = _ids(doc)
    doc = copy.deepcopy(doc)
    next(c for c in doc["clusters"] if c["id"] == ids["U1"])["status"] = "placed"
    doc["progress"] = {"seed": 1, "bodies": {ids["U1"]: {"state": "placed"}}}
    ops = [
        {
            "op": "set_region",
            "region": {"id": "analog", "domain": "analog", "polygon_mm": [[0, 0], [20, 0], [20, 20]]},
        },
        {
            "op": "set",
            "cluster": ids["U1"],
            "fields": {"region": "analog", "slack_mm": 2.5, "member_slack_mm": {"C1": 4}},
        },
        {"op": "params", "params": {"split": {"start_parts": 8}, "slack_mm": 1.5}},
        {"op": "reset", "cluster": ids["U1"]},
    ]
    out, results = apply_ops(doc, ops, static, intent, "person")
    assert all(r["ok"] for r in results), results
    c = next(c for c in out["clusters"] if c["id"] == ids["U1"])
    assert c["status"] == "todo" and c["region"] == "analog" and c["slack_mm"] == 2.5
    assert list(c["member_slack_mm"].values()) == [4]
    assert out["params"]["split"]["start_parts"] == 8 and out["params"]["slack_mm"] == 1.5
    assert "bodies" not in out.get("progress", {}) or ids["U1"] not in out["progress"]["bodies"]
    plan = model.load_plan(out, static, intent)
    c1 = static.index[next(f.key for f in static.footprints if f.ref == "C1")]
    assert plan.slack_nm(c1, "assemble") == 2_000_000  # 4 mm x 0.5
    assert plan.slack_nm(c1, "stage") == 0 and plan.slack_nm(c1, "refine") is None
    u1 = static.index[next(f.key for f in static.footprints if f.ref == "U1")]
    assert plan.slack_nm(u1, "floorplan") == 2_500_000
    _, bad = apply_ops(out, [{"op": "params", "params": {"nope": 1}}], static, intent, "x")
    assert not bad[0]["ok"]  # unknown parameter
    _, bad = apply_ops(
        out,
        [
            {"op": "set", "cluster": ids["U2"], "fields": {"order": 3}},
            {"op": "remove_region", "id": "analog"},
        ],
        static,
        intent,
        "x",
    )
    assert [r["ok"] for r in bad] == [
        True,
        False,
    ]  # the region is still in use: the op that removed it is named
    assert "unknown region" in bad[1]["error"]["message"]


def test_edit_order_is_a_constant_of_the_contract() -> None:
    assert MAX_OPS == 200
