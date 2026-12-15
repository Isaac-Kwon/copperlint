"""The cluster ``placement`` field: inheritance, validation, hashes, who may set it (HP-AC1)."""

from __future__ import annotations

from typing import Any

import pytest

from copperlint.intent.assembly import edits, hand, model
from copperlint.intent.assembly.graph import build_graph
from copperlint.intent.assembly.plancheck import check_plan, read_plan

from .boards import build, cap, ic


def _static() -> Any:
    parts = [ic(f"U{i}", [f"V{i}"]) for i in range(1, 5)] + [cap("C2", "V2")]
    return build(parts)[0]


def _doc(static: Any, *clusters: tuple[str, str | None, list[str], str | None]) -> dict[str, Any]:
    """``(id, parent, refs, placement)``; a cluster without refs is a block, else seeded by its first."""
    key = {f.ref: f.key for f in static.footprints}
    out: list[dict[str, Any]] = []
    for cid, parent, refs, placement in clusters:
        c: dict[str, Any] = {
            "id": cid, "parent": parent, "kind": "block" if not refs else "digital",
            "seed": {"id": key[refs[0]]} if refs else None, "members": [{"id": key[r]} for r in refs],
        }  # fmt: skip
        if placement is not None:
            c["placement"] = placement
        out.append(c)
    return {"schema": model.SCHEMA, "board": {"file": "b.kicad_pcb"}, "clusters": out}


def _tree(static: Any, **place: str | None) -> dict[str, Any]:
    return _doc(
        static,
        ("top", None, [], place.get("top")),
        ("a", "top", ["U1"], place.get("a")),
        ("b", "top", ["U2", "C2"], place.get("b")),
        ("c", "b", ["U3"], place.get("c")),
        ("d", None, ["U4"], place.get("d")),
    )


def test_placement_is_inherited_a_child_overrides_and_absent_means_ai() -> None:
    static = _static()
    doc = model.normalize(_tree(static, top="person", b="ai"), static)
    plan = model.load_plan(doc, static, {})
    got = {c.id: plan.placement_of(c.id) for c in plan.clusters}
    assert got == {"top": "person", "a": "person", "b": "ai", "c": "ai", "d": "ai"}
    # an explicit ai is kept by normalize: it is what hands a child back under a hand parent
    assert next(c for c in doc["clusters"] if c["id"] == "b")["placement"] == "ai"
    assert "placement" not in next(c for c in doc["clusters"] if c["id"] == "d")


def test_hand_roots_groups_and_rows() -> None:
    static = _static()
    doc = model.normalize(_tree(static, top="person", b="ai", d="person_inside"), static)
    plan = model.load_plan(doc, static, {})
    assert hand.hand_roots(plan) == ("d", "top")  # roots by (order, id)
    assert hand.hand_root_of(plan, "a") == "top" and hand.hand_root_of(plan, "b") is None
    assert hand.hand_root_of(plan, "d") == "d" and hand.hand_root_of(plan, "c") is None
    rows = {f.ref: i for i, f in enumerate(static.footprints)}
    # the group has every member row of its subtree, the ai child included
    assert hand.group_rows(plan, "top") == tuple(sorted(rows[r] for r in ("U1", "U2", "C2", "U3")))
    # but the run stages the ai child itself: it is not one of the rows the person holds
    assert hand.open_rows(plan) == frozenset(rows[r] for r in ("U1", "U4"))
    assert hand.held_back(plan) == frozenset({"top", "a", "d"})  # the ai child b (and c) are staged first


def test_a_person_group_under_a_person_inside_one_is_refused_the_reverse_acts_as_person() -> None:
    static = _static()
    bad = _tree(static, top="person_inside", a="person")
    with pytest.raises(model.PlanError) as exc:
        model.validate(bad)
    assert exc.value.code == "invalid_plan" and "clusters[1].placement" in exc.value.path
    nested = _tree(static, top="person", a="person_inside")
    model.validate(nested)  # valid
    plan = model.load_plan(model.normalize(nested, static), static, {})
    assert hand.hand_roots(plan) == ("top",)  # one group, placed as person
    st, facts, intent_doc = build([ic(f"U{i}", [f"V{i}"]) for i in range(1, 5)] + [cap("C2", "V2")])
    graph = build_graph(st, facts, intent_doc, plan.params)
    chk = check_plan(graph, st, plan.params, read_plan(st, facts, intent_doc, plan.params, doc=nested))
    assert [w["code"] for w in chk["warnings"] if w["code"] == "hand_nested"] == ["hand_nested"]
    flat = check_plan(graph, st, plan.params, read_plan(st, facts, intent_doc, plan.params, doc=_tree(st)))
    assert "hand_nested" not in [w["code"] for w in flat["warnings"]]
    with pytest.raises(model.PlanError):
        model.validate(_tree(static, top="sideways"))


def test_old_plans_keep_their_hash_and_a_placement_change_drops_a_review() -> None:
    static = _static()
    plain = model.normalize(_tree(static), static)
    assert all("placement" not in c for c in plain["clusters"])
    same = model.normalize(_tree(static, top=None), static)
    assert same["plan_hash"] == plain["plan_hash"]
    set_p = model.normalize(_tree(static, d="person"), static)
    assert set_p["plan_hash"] != plain["plan_hash"]
    assert model.doc_hash(set_p) != model.doc_hash(plain)
    reviewed = {
        **plain,
        "review": {"state": "reviewed", "by": "x", "at": None, "plan_hash": plain["plan_hash"]},
    }
    assert model.effective_review(reviewed) == "reviewed"
    edited = {**set_p, "review": reviewed["review"]}
    assert model.effective_review(edited) != "reviewed"


def _ops(
    static: Any, doc: dict[str, Any], actor: str, value: Any
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    op = {"op": "set", "cluster": "d", "fields": {"placement": value}}
    return edits.apply_ops(doc, [op], static, {}, actor)


def test_only_a_person_sets_placement() -> None:
    static = _static()
    doc = model.normalize(_tree(static), static)
    for actor in ("agent:claude", "planner", "proposer", "mcp"):
        out, res = _ops(static, doc, actor, "person")
        assert not res[0]["ok"] and res[0]["error"]["code"] == "person_only"
        assert out["plan_hash"] == doc["plan_hash"]  # nothing written
    out, res = _ops(static, doc, "human:ui", "person_inside")
    assert res[0]["ok"]
    d = next(c for c in out["clusters"] if c["id"] == "d")
    assert d["placement"] == "person_inside" and d["edited_by"] == "human:ui"
    assert out["plan_hash"] != doc["plan_hash"]
    back, res = _ops(static, out, "human:ui", None)  # null = inherit
    assert res[0]["ok"] and back["plan_hash"] == doc["plan_hash"]
    assert all("placement" not in c for c in back["clusters"])
    _, res = _ops(static, doc, "human:ui", "robot")
    assert not res[0]["ok"] and res[0]["error"]["code"] == "invalid_plan"


def test_an_agent_cannot_restructure_an_open_hand_group() -> None:
    static = _static()
    doc = model.normalize(_tree(static, top="person"), static)
    key = {f.ref: f.key for f in static.footprints}
    ops: list[dict[str, Any]] = [
        {"op": "set_parent", "cluster": "a", "parent": None},
        {"op": "remove", "cluster": "a"},
        {"op": "move_members", "members": [key["U1"]], "to": None},
        {"op": "move_members", "members": [key["U4"]], "to": "a"},
    ]
    for op in ops:
        _, res = edits.apply_ops(doc, [op], static, {}, "agent:claude")
        assert not res[0]["ok"] and res[0]["error"]["code"] == "hand_group", op
        _, ok = edits.apply_ops(doc, [op], static, {}, "human:ui")
        assert ok[0]["ok"], (op, ok)
    # outside a hand group, or once it is done, an agent edits as before
    _, res = edits.apply_ops(
        doc, [{"op": "set_parent", "cluster": "d", "parent": "top"}], static, {}, "agent:x"
    )
    assert not res[0]["ok"]  # d moves into the group
    _, res = edits.apply_ops(
        doc, [{"op": "set", "cluster": "d", "fields": {"note": "x"}}], static, {}, "agent:x"
    )
    assert res[0]["ok"]
