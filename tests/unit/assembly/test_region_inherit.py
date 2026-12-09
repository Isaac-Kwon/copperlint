"""A group's region holds the group and everything under it: children take the nearest ancestor's region,
removing or merging a group writes its region into the children that would lose it, and the plan hash
covers only what was written."""

from __future__ import annotations

from typing import Any

from copperlint.intent.assembly import model
from copperlint.intent.assembly.edits import apply_ops
from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import propose_plan

from .boards import build, cap, ic, res

REGION = {"id": "east", "domain": None, "edge_band": {"edge": "E", "depth_mm": 10}}
OTHER = {"id": "west", "domain": None, "edge_band": {"edge": "W", "depth_mm": 10}}


def _setup() -> tuple[Any, Any, dict[str, Any], dict[str, str]]:
    parts = [
        ic("U1", ["+3V3"], ["S"]),
        ic("U2", ["+3V3"], sheet="B"),
        cap("C1", "+3V3"),
        cap("C2", "+3V3", sheet="B"),
        res("R1", "S", "GND"),
        res("R2", "S", "GND"),
    ]
    static, facts, intent = build(parts)
    doc = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb").doc
    ids = {c["seed"]["ref"]: c["id"] for c in doc["clusters"] if c["seed"]}
    return static, intent, doc, ids


def _block(static: Any, intent: Any, doc: dict[str, Any], ids: dict[str, str], *extra: dict[str, Any]) -> Any:
    """``blk`` (region east, own member R2) over the leaves of U1 and U2."""
    ops = [
        {"op": "set_region", "region": REGION},
        {"op": "set_region", "region": OTHER},
        {"op": "add", "id": "blk", "kind": "block", "seed": "R2", "members": ["R2"]},
        {"op": "set_parent", "cluster": ids["U1"], "parent": "blk"},
        {"op": "set_parent", "cluster": ids["U2"], "parent": "blk"},
        {"op": "set", "cluster": "blk", "fields": {"region": "east"}},
        *extra,
    ]
    out, results = apply_ops(doc, ops, static, intent, "person")
    assert all(r["ok"] for r in results), results
    return out, results


def _row(static: Any, ref: str) -> int:
    return static.index[next(f.key for f in static.footprints if f.ref == ref)]


def test_children_take_the_nearest_ancestors_region_and_the_hash_keeps_what_was_written() -> None:
    static, intent, doc, ids = _setup()
    west = {"op": "set", "cluster": ids["U2"], "fields": {"region": "west"}}
    out, _ = _block(static, intent, doc, ids, west)
    by = {c["id"]: c for c in out["clusters"]}
    assert by[ids["U1"]]["region"] is None  # nothing written into the child
    plan = model.load_plan(out, static, intent)
    assert plan.region_of("blk") == "east"
    assert plan.region_of(ids["U1"]) == "east"  # inherited
    assert plan.region_of(ids["U2"]) == "west"  # its own wins
    assert plan.row_region[_row(static, "U1")] == "east" and plan.row_region[_row(static, "R2")] == "east"
    assert plan.row_region[_row(static, "U2")] == "west"
    assert _row(static, "R1") not in plan.row_region or plan.row_region[_row(static, "R1")] == "east"
    # resolving at use leaves the plan hash as the file has it: a child's region written equal to the
    # inherited one is a different plan text, so a different hash
    again = dict(out)
    again["clusters"] = [dict(c) for c in out["clusters"]]
    next(c for c in again["clusters"] if c["id"] == ids["U1"])["region"] = "east"
    assert model.plan_hash(again) != model.plan_hash(out)
    assert model.load_plan(again, static, intent).row_region == plan.row_region


def test_removing_a_regioned_block_writes_its_region_into_the_children() -> None:
    static, intent, doc, ids = _setup()
    out, _ = _block(static, intent, doc, ids)
    after, results = apply_ops(out, [{"op": "remove", "cluster": "blk"}], static, intent, "person")
    assert results[0]["ok"] and results[0].get("region_kept") == sorted([ids["U1"], ids["U2"]])
    by = {c["id"]: c for c in after["clusters"]}
    assert by[ids["U1"]]["parent"] is None and by[ids["U1"]]["region"] == "east"
    plan = model.load_plan(after, static, intent)
    assert plan.row_region[_row(static, "U1")] == "east" and plan.row_region[_row(static, "U2")] == "east"


def test_a_child_with_its_own_region_or_under_the_same_region_is_left_alone() -> None:
    static, intent, doc, ids = _setup()
    west = {"op": "set", "cluster": ids["U2"], "fields": {"region": "west"}}
    out, _ = _block(static, intent, doc, ids, west)
    # a top block in the same region: the children would keep it through the new parent
    out2, results = apply_ops(
        out,
        [
            {"op": "add", "id": "top", "kind": "block", "seed": "R1", "members": ["R1"], "children": ["blk"]},
            {"op": "set", "cluster": "top", "fields": {"region": "east"}},
            {"op": "remove", "cluster": "blk"},
        ],
        static,
        intent,
        "person",
    )
    assert all(r["ok"] for r in results), results
    assert "region_kept" not in results[2]
    by = {c["id"]: c for c in out2["clusters"]}
    assert by[ids["U1"]]["parent"] == "top" and by[ids["U1"]]["region"] is None
    assert by[ids["U2"]]["region"] == "west"


def test_merging_a_block_keeps_its_childrens_region() -> None:
    static, intent, doc, ids = _setup()
    out, _ = _block(static, intent, doc, ids)
    after, results = apply_ops(
        out,
        [
            {"op": "add", "id": "dst", "kind": "block", "seed": "R1", "members": ["R1"]},
            {"op": "merge_into", "cluster": "blk", "into": "dst"},
        ],
        static,
        intent,
        "person",
    )
    assert all(r["ok"] for r in results), results
    by = {c["id"]: c for c in after["clusters"]}
    assert by[ids["U1"]]["parent"] == "dst" and by[ids["U1"]]["region"] == "east"


def test_merging_a_regioned_group_reports_the_members_that_leave_its_region() -> None:
    """blk (region east) merged into dst (no region): its children keep east, its own member R2 now follows
    dst; the result says so (``region_lost``). Into a group of the same region nothing is lost."""
    static, intent, doc, ids = _setup()
    out, _ = _block(static, intent, doc, ids)
    r2 = next(m["id"] for c in out["clusters"] if c["id"] == "blk" for m in c["members"])
    ops: list[dict[str, Any]] = [
        {"op": "add", "id": "dst", "kind": "block", "seed": "R1", "members": ["R1"]},
        {"op": "merge_into", "cluster": "blk", "into": "dst"},
    ]
    _after, results = apply_ops(out, ops, static, intent, "person")
    assert results[1]["ok"] and results[1].get("region_lost") == [r2]
    same = [*ops[:1], {"op": "set", "cluster": "dst", "fields": {"region": "east"}}, ops[1]]
    _after, results = apply_ops(out, same, static, intent, "person")
    assert results[2]["ok"] and "region_lost" not in results[2]


def test_a_replaced_plan_restarts_a_placed_group_whose_region_in_effect_changed() -> None:
    """carry_over keeps a placed leaf only while the same region holds it: its parent's region (inherited,
    nothing written on the leaf) changing, or the region redrawn, starts it over; writing the inherited
    region onto the leaf keeps it."""
    from copy import deepcopy

    from copperlint.intent.assembly.edits import carry_over

    static, intent, doc, ids = _setup()
    old, _ = _block(static, intent, doc, ids)
    leaf = ids["U1"]
    for c in old["clusters"]:
        if c["id"] == leaf:
            c["status"] = "placed"

    def replaced(change: Any) -> str:
        new = deepcopy(old)
        change(new)
        carry_over(old, new)
        return next(c["status"] for c in new["clusters"] if c["id"] == leaf)

    def to_west(d: dict[str, Any]) -> None:
        next(c for c in d["clusters"] if c["id"] == "blk")["region"] = "west"

    def redraw(d: dict[str, Any]) -> None:
        next(r for r in d["regions"] if r["id"] == "east")["edge_band"] = {"edge": "E", "depth_mm": 20}

    def write_it(d: dict[str, Any]) -> None:
        next(c for c in d["clusters"] if c["id"] == leaf)["region"] = "east"

    assert replaced(lambda d: None) == "placed"
    assert replaced(to_west) == "todo"
    assert replaced(redraw) == "todo"
    assert replaced(write_it) == "placed"
