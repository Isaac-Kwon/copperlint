"""The assembly contract: example, semantic checks, resolution and review (AS-1, AS-3, AS-4, AS-5)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from copperlint.core.model import BoardStatic, Footprint
from copperlint.intent.assembly import model
from copperlint.intent.assembly.edits import apply_ops
from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import propose_plan

from .boards import build, cap, ic, res

EXAMPLE = Path(__file__).resolve().parents[3] / "schemas" / "examples" / "assembly.example.yaml"


def example() -> dict[str, Any]:
    return model.loads(EXAMPLE.read_text(encoding="utf-8"))


def test_example_is_valid_and_in_writer_form() -> None:
    doc = example()
    model.validate(doc)
    assert model.dumps(model.normalize(doc)) == EXAMPLE.read_text(encoding="utf-8")
    assert doc["plan_hash"] == model.plan_hash(doc)


def _set(doc: dict[str, Any], path: list[Any], value: Any) -> dict[str, Any]:
    doc = copy.deepcopy(doc)
    node: Any = doc
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = value
    return doc


KEY = "/5d1e7c2a-0000-4000-8000-0000000000"
CL = ["clusters", 2]  # cl-3f9a0c2d1e: seed U4 with members U4, C41, C42; parent blk-analog-ch1


@pytest.mark.parametrize(
    ("path", "value", "where"),
    [
        (["clusters", 0, "parent"], "cl-3f9a0c2d1e", "clusters[0].parent"),  # cycle
        ([*CL, "parent"], "nope", "clusters[2].parent"),
        ([*CL, "seed"], {"id": KEY + "99"}, "clusters[2].seed.id"),  # seed not a member
        ([*CL, "seed"], None, "clusters[2].seed"),  # null seed without children
        ([*CL, "region"], "nowhere", "clusters[2].region"),
        ([*CL, "region"], ["edge-n"], "clusters[2].region"),  # not a string: no crash on hashing
        ([*CL, "region"], {"id": "edge-n"}, "clusters[2].region"),
        ([*CL, "members", 1, "id"], KEY + "40", "clusters[2].members[1].id"),  # duplicate in one cluster
        ([*CL, "member_slack_mm"], {KEY + "20": 1}, "clusters[2].member_slack_mm"),  # not in subtree
        ([*CL, "order"], 10000, "clusters[2].order"),
        ([*CL, "slack_mm"], 51, "clusters[2].slack_mm"),
        (["clusters", 1, "id"], "blk-analog-ch1", "clusters[1].id"),  # duplicate id
        (
            ["regions", 0, "polygon_mm"],
            [[0, 0], [10, 10], [10, 0], [0, 10]],
            "regions[0].polygon_mm",
        ),  # bowtie
        (
            ["regions", 0, "polygon_mm"],
            [[0, 0], [1, 1], [2, 2]],
            "regions[0].polygon_mm",
        ),  # no area: collinear
        (["regions", 0, "polygon_mm"], [[0, 0], [0, 0], [5, 5]], "regions[0].polygon_mm"),
        (["regions", 0, "id"], "edge-n", "regions[1].id"),
        (["params", "split", "start_parts"], 1, "params.split.start_parts"),
        (["review", "state"], "approved", "review.state"),
    ],
)
def test_semantic_rows_give_invalid_plan_with_a_path(path: list[Any], value: Any, where: str) -> None:
    with pytest.raises(model.PlanError) as err:
        model.validate(_set(example(), path, value))
    assert err.value.code == "invalid_plan"
    assert err.value.path.startswith(where)


def test_member_of_two_clusters_is_rejected() -> None:
    doc = example()
    doc["clusters"][0]["members"].append({"id": KEY + "41"})
    with pytest.raises(model.PlanError) as err:
        model.validate(doc)
    assert err.value.path == "clusters[2].members[1].id"


def _chain(n: int) -> dict[str, Any]:
    doc = example()
    doc["clusters"] = [
        {
            "id": f"c{i}",
            "kind": "block" if i < n - 1 else "digital",
            "parent": None if i == 0 else f"c{i - 1}",
            "seed": None if i < n - 1 else {"id": KEY + "40"},
            "members": [] if i < n - 1 else [{"id": KEY + "40"}],
            "order": 0,
        }
        for i in range(n)
    ]
    doc["regions"] = []
    return doc


def test_depth_eight_is_the_limit() -> None:
    model.validate(_chain(8))
    with pytest.raises(model.PlanError) as err:
        model.validate(_chain(9))
    assert err.value.code == "invalid_plan" and err.value.path.endswith(".parent")


def test_board_mismatch() -> None:
    static, _, intent = build([ic("U1", ["+3V3"])])
    d = propose_plan(static, *build([ic("U1", ["+3V3"])])[1:], DEFAULT, None, board_file="a.kicad_pcb")
    model.load_plan(d.doc, static, intent, board_file="a.kicad_pcb")
    with pytest.raises(model.PlanError) as err:
        model.load_plan(d.doc, static, intent, board_file="b.kicad_pcb")
    assert err.value.code == "plan_board_mismatch"


# AS-3 ------------------------------------------------------------------------------------------------


def _board() -> tuple[BoardStatic, dict[str, Any], dict[str, Any]]:
    return build([ic("U1", ["+3V3"], ["S"]), cap("C1", "+3V3"), cap("C2", "+3V3"), res("R1", "S", "GND")])


def _swap_refs(static: BoardStatic, a: str, b: str) -> BoardStatic:
    def swapped(fp: Footprint) -> Footprint:
        ref = {a: b, b: a}.get(fp.ref, fp.ref)
        return Footprint(**{**{f: getattr(fp, f) for f in fp.__dataclass_fields__}, "ref": ref})

    return BoardStatic(tuple(swapped(f) for f in static.footprints), static.nets, static.stackup)


def test_swapped_refs_resolve_to_the_same_rows() -> None:
    static, facts, intent = _board()
    d = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    rows = {c.id: c.rows for c in model.load_plan(d.doc, static, intent).clusters}
    after = _swap_refs(static, "C1", "C2")
    plan = model.load_plan(d.doc, after, intent)
    assert {c.id: c.rows for c in plan.clusters} == rows
    assert [w for w in plan.warnings if w[0] != "new_parts"] == []


def test_stale_id_with_a_unique_ref_resolves_by_ref() -> None:
    static, facts, intent = _board()
    d = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    doc = copy.deepcopy(d.doc)
    leaf = next(c for c in doc["clusters"] if c["seed"] and c["seed"]["ref"] == "U1")
    member = next(m for m in leaf["members"] if m["ref"] == "C1")
    member["id"] = "/sA/pGONE"
    plan = model.load_plan(doc, static, intent)
    assert [w[0] for w in plan.warnings if w[0] != "new_parts"] == ["resolved_by_ref"]
    row = static.index[next(f.key for f in static.footprints if f.ref == "C1")]
    assert row in plan.cluster(leaf["id"]).rows  # type: ignore[union-attr]
    refreshed = model.normalize(doc, static)
    ids = {m["id"] for c in refreshed["clusters"] for m in c["members"]}
    assert "/sA/pGONE" not in ids and static.footprints[row].key in ids


def test_ambiguous_ref_is_unresolved() -> None:
    static, facts, intent = _board()
    d = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    dup = _swap_refs(static, "C1", "C1")
    fps = [
        Footprint(
            **{
                **{f: getattr(fp, f) for f in fp.__dataclass_fields__},
                "ref": "C1" if fp.ref == "C2" else fp.ref,
            }
        )
        for fp in dup.footprints
    ]
    static2 = BoardStatic(tuple(fps), static.nets, static.stackup)
    doc = copy.deepcopy(d.doc)
    leaf = next(c for c in doc["clusters"] if c["seed"] and c["seed"]["ref"] == "U1")
    next(m for m in leaf["members"] if m["ref"] == "C1")["id"] = "/sA/pGONE"
    plan = model.load_plan(doc, static2, intent)
    assert [w[0] for w in plan.warnings if w[0] != "new_parts"] == ["unresolved_member"]


def test_parts_in_no_cluster_are_loose() -> None:
    static, facts, intent = _board()
    d = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    plan = model.load_plan(d.doc, static, intent)
    assert [static.footprints[r].ref for r in plan.loose] == ["R1"]


# AS-5 ------------------------------------------------------------------------------------------------


def test_edit_of_a_hashed_field_drops_the_review() -> None:
    doc = example()
    doc["review"] = {
        "state": "reviewed",
        "by": "person",
        "at": "2026-12-08T10:00:00Z",
        "plan_hash": doc["plan_hash"],
    }
    assert model.effective_review(doc) == "reviewed"
    edited = _set(doc, [*CL, "order"], 5)
    assert model.effective_review(edited) == "none"
    noted = _set(doc, [*CL, "note"], "hello")
    assert model.effective_review(noted) == "reviewed"


def test_mcp_cannot_set_reviewed() -> None:
    static, facts, intent = _board()
    d = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    out, results = apply_ops(
        d.doc, [{"op": "review", "state": "reviewed"}], static, intent, "mcp:claude-code"
    )
    assert results[0]["error"]["code"] == "forbidden_review"
    assert out["review"]["state"] == "none"
    out, results = apply_ops(d.doc, [{"op": "review", "state": "skipped"}], static, intent, "mcp:claude-code")
    assert (
        results[0]["ok"] and out["review"]["state"] == "skipped" and out["review"]["by"] == "mcp:claude-code"
    )
    assert model.effective_review(out) == "skipped"


def test_a_stale_id_whose_ref_names_a_part_another_member_holds_by_id_stays_unresolved() -> None:
    static, facts, intent = _board()
    d = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    doc = copy.deepcopy(d.doc)
    leaf = next(c for c in doc["clusters"] if c["seed"] and c["seed"]["ref"] == "U1")
    member = next(m for m in leaf["members"] if m["ref"] == "C1")
    other = next((c for c in doc["clusters"] if c is not leaf), leaf)
    other["members"].append({**member, "id": "/sA/pGONE"})
    plan = model.load_plan(doc, static, intent)  # loads: the later member is left unresolved
    row = static.index[member["id"]]
    assert [w[0] for w in plan.warnings if w[0] != "new_parts"] == ["duplicate_member"]
    assert member["id"] in next(w[1] for w in plan.warnings if w[0] == "duplicate_member")
    assert sum(1 for c in plan.clusters for m in c.members if m.row == row) == 1
    gone = next(m for c in plan.clusters for m in c.members if m.id == "/sA/pGONE")
    assert gone.row is None
    refreshed = model.normalize(doc, static)  # the writer never puts two members on one part
    model.load_plan(refreshed, static, intent)
    ids = [m["id"] for c in refreshed["clusters"] for m in c["members"]]
    assert ids.count(member["id"]) == 1 and "/sA/pGONE" in ids


def test_two_stale_ids_that_resolve_to_one_part_leave_the_later_unresolved() -> None:
    static, facts, intent = _board()
    d = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    doc = copy.deepcopy(d.doc)
    leaf = next(c for c in doc["clusters"] if c["seed"] and c["seed"]["ref"] == "U1")
    member = next(m for m in leaf["members"] if m["ref"] == "C1")
    key = member["id"]
    member["id"] = "/sA/pGONE1"
    other = next((c for c in doc["clusters"] if c is not leaf), leaf)
    other["members"].append({"id": "/sA/pGONE2", "ref": "C1"})
    plan = model.load_plan(doc, static, intent)
    order = [m["id"] for c in doc["clusters"] for m in c["members"] if m["id"].startswith("/sA/pGONE")]
    codes = sorted(w[0] for w in plan.warnings if w[0] != "new_parts")
    assert codes == ["duplicate_member", "resolved_by_ref"]
    row = {m.id: m.row for c in plan.clusters for m in c.members}
    assert row[order[0]] == static.index[key] and row[order[1]] is None  # the later one stays unresolved
    refreshed = model.normalize(doc, static)
    model.load_plan(refreshed, static, intent)
    ids = [m["id"] for c in refreshed["clusters"] for m in c["members"]]
    assert ids.count(key) == 1
