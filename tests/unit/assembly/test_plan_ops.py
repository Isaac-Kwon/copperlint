"""Plan edits as one sequence: seed moves out of one-part leaves, remove to the parent, new blocks with
children, merge_into, end-of-batch checks, provenance, the doc hash, and a planner's real edit pattern."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from copperlint.intent.assembly import model
from copperlint.intent.assembly.edits import MAX_OPS, apply_ops, carry_over, diff

from .boards import build, cap, conn, ic, res, sym

SCHEMA = Path(__file__).resolve().parents[3] / "schemas" / "assembly.schema.json"
ACTOR = "agent:claude-code-1a2b3c4d"
AT = "2026-12-08T12:00:00Z"


def _board() -> tuple[Any, Any]:
    parts = [
        ic("U250", ["AVDD"], ["S1"], sheet="CH"),
        cap("C250", "AVDD", sheet="CH"),
        ic("U305", ["AVDD"], ["S1"], sheet="CH"),
        ic("U1503", ["AVDD"], ["S1"], sheet="CH"),
        res("R1", "S1", "GND", sheet="CH"),
        ic("U1604", ["P15"], sheet="PWR"),
        cap("C1604", "P15", sheet="PWR"),
        ic("U1602", ["AVDD12"], sheet="PWR"),
        cap("C1602", "AVDD12", sheet="PWR"),
        cap("C1622", "AVDD12", sheet="PWR"),
        ic("U1607", ["P15"], sheet="PWR"),
        conn("J1601", ["P15", "GND"], sheet="PWR"),
        res("D1608", "P15", "GND", sheet="PWR"),
        ic("U312", ["AVDD15"], sheet="R"),
        ic("U102", ["AVDD12"], sheet="R"),
        cap("C101", "AVDD12", sheet="R"),
        cap("C102", "AVDD12", sheet="R"),
        ic("U101", ["AVDD12"], sheet="R"),
        conn("U1801", ["S1", "GND"], sheet="COM"),
    ]
    static, _facts, intent = build(parts)
    return static, intent


def _m(sheet: str, ref: str, tie: str | None = None) -> dict[str, Any]:
    m: dict[str, Any] = {"id": sym(sheet, ref), "ref": ref}
    if tie:
        m.update(tie="PROX-DECAP", via=tie)
    return m


def _c(
    cid: str, parent: str | None, seed: str | None, members: list[dict[str, Any]], **kw: Any
) -> dict[str, Any]:
    seed_m = next((m for m in members if m["ref"] == seed), None)
    return {
        "id": cid,
        "label": kw.get("label", ""),
        "parent": parent,
        "kind": kw.get("kind", "block" if seed is None else "analog_fe"),
        "domain": None,
        "seed": None if seed_m is None else {"id": seed_m["id"], "ref": seed},
        "members": members,
        "order": kw.get("order", 0),
        "status": "todo",
        "origin": "proposer",
        "note": "",
        **({"member_slack_mm": kw["slack"]} if "slack" in kw else {}),
    }


def _plan(static: Any) -> dict[str, Any]:
    """A draft with the patterns a planner met on a real board."""
    doc = {
        "schema": model.SCHEMA,
        "board": {"file": "b.kicad_pcb"},
        "clusters": [
            _c("blk-ch", None, None, [_m("CH", "R1")], order=30),
            _c("lf-u250", "blk-ch", "U250", [_m("CH", "U250"), _m("CH", "C250", "sheet")]),
            _c("lf-u305", "blk-ch", "U305", [_m("CH", "U305")], order=10),
            _c("lf-u1503", "blk-ch", "U1503", [_m("CH", "U1503")], order=20),
            _c("blk-pwr", None, None, [], order=0),
            _c("lf-u1604", "blk-pwr", "U1604", [_m("PWR", "U1604"), _m("PWR", "C1604", "sheet")]),
            _c(
                "lf-u1602",
                "blk-pwr",
                "U1602",
                [_m("PWR", "U1602"), _m("PWR", "C1602", "sheet"), _m("PWR", "C1622", "shared_rail")],
                order=10,
                slack={sym("PWR", "C1622"): 2.0},
            ),
            _c("lf-u1607", "blk-pwr", "U1607", [_m("PWR", "U1607")], order=20),
            _c("lf-j1601", "blk-pwr", "J1601", [_m("PWR", "J1601"), _m("PWR", "D1608")], order=30),
            _c("lf-u312", None, "U312", [_m("R", "U312")], order=50),
            _c(
                "lf-u102",
                None,
                "U102",
                [_m("R", "U102"), _m("R", "C101", "sheet"), _m("R", "C102", "sheet")],
                order=51,
            ),
            _c("lf-u101", None, "U101", [_m("R", "U101")], order=52),
            _c("lf-u1801", None, "U1801", [_m("COM", "U1801")], order=60),
        ],
    }
    model.validate(doc)
    return model.normalize(doc, static)


def _by(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in doc["clusters"]}


def _refs(c: dict[str, Any]) -> list[str]:
    return sorted(m["ref"] for m in c["members"])


def _ok(results: list[dict[str, Any]]) -> None:
    assert all(r["ok"] for r in results), [r for r in results if not r["ok"]]


# --------------------------------------------------------------------------- ops


def test_moving_the_seed_out_of_a_one_part_leaf_dissolves_it() -> None:
    static, intent = _board()
    doc = _plan(static)
    out, results = apply_ops(
        doc, [{"op": "move_members", "members": ["U1503"], "to": "lf-u250"}], static, intent, ACTOR
    )
    _ok(results)
    assert results[0]["dissolved"] == ["lf-u1503"] and results[0]["unseeded"] == ["lf-u1503"]
    by = _by(out)
    assert "lf-u1503" not in by and _refs(by["lf-u250"]) == ["C250", "U1503", "U250"]


def test_moving_the_seed_of_a_bigger_leaf_takes_a_new_seed_or_names_the_cluster() -> None:
    static, intent = _board()
    doc = _plan(static)
    _, results = apply_ops(
        doc, [{"op": "move_members", "members": ["U1602"], "to": "blk-pwr"}], static, intent, ACTOR
    )
    assert results[0]["error"]["code"] == "invalid_plan" and "lf-u1602" in results[0]["error"]["message"]
    out, results = apply_ops(
        doc,
        [{"op": "move_members", "members": ["U1602"], "to": "blk-pwr", "new_seed": "C1602"}],
        static,
        intent,
        ACTOR,
    )
    _ok(results)
    assert _by(out)["lf-u1602"]["seed"]["ref"] == "C1602" and "unseeded" not in results[0]
    # a later op of the same call may set the seed instead
    out2, results = apply_ops(
        doc,
        [
            {"op": "move_members", "members": ["U1602"], "to": "blk-pwr"},
            {"op": "set", "cluster": "lf-u1602", "fields": {"seed": "C1622"}},
        ],
        static,
        intent,
        ACTOR,
    )
    _ok(results)
    assert _by(out2)["lf-u1602"]["seed"]["ref"] == "C1622"
    _, results = apply_ops(
        doc,
        [{"op": "move_members", "members": ["C250"], "to": None, "new_seed": "C1602"}],
        static,
        intent,
        ACTOR,
    )
    assert "still has a seed" in results[0]["error"]["message"]


def test_remove_hands_the_members_to_the_parent_by_default() -> None:
    static, intent = _board()
    doc = _plan(static)
    out, results = apply_ops(
        doc,
        [
            {"op": "remove", "cluster": "lf-u305"},
            {"op": "remove", "cluster": "lf-u1503", "members_to": "loose"},
            {"op": "remove", "cluster": "lf-u312"},  # a root: there is no parent, so loose
        ],
        static,
        intent,
        ACTOR,
    )
    _ok(results)
    assert [r["members_to"] for r in results] == ["blk-ch", None, None]
    by = _by(out)
    assert _refs(by["blk-ch"]) == ["R1", "U305"]
    held = {m["ref"] for c in out["clusters"] for m in c["members"]}
    assert "U1503" not in held and "U312" not in held
    _, results = apply_ops(
        doc, [{"op": "remove", "cluster": "lf-u305", "members_to": "up"}], static, intent, ACTOR
    )
    assert results[0]["error"]["code"] == "invalid_plan"


def test_an_empty_block_takes_children_in_the_same_call() -> None:
    static, intent = _board()
    doc = _plan(static)
    out, results = apply_ops(
        doc,
        [
            {"op": "add", "id": "blk-shared", "kind": "block", "order": 50},
            {"op": "set_parent", "cluster": "lf-u102", "parent": "blk-shared"},
            {"op": "set_parent", "cluster": "lf-u101", "parent": "blk-shared"},
        ],
        static,
        intent,
        ACTOR,
    )
    _ok(results)
    by = _by(out)
    assert by["blk-shared"]["seed"] is None and by["lf-u101"]["parent"] == "blk-shared"
    out2, results = apply_ops(
        doc,
        [{"op": "add", "id": "blk-shared", "kind": "block", "children": ["lf-u102", "lf-u101"]}],
        static,
        intent,
        ACTOR,
    )
    _ok(results)
    assert out2["plan_hash"] != doc["plan_hash"] and _by(out2)["lf-u102"]["parent"] == "blk-shared"
    _, results = apply_ops(doc, [{"op": "add", "id": "blk-empty", "kind": "block"}], static, intent, ACTOR)
    assert not results[0]["ok"] and "no members and no children" in results[0]["error"]["message"]
    _, results = apply_ops(
        doc, [{"op": "add", "id": "blk-x", "kind": "block", "parent": "lf-u250", "children": ["blk-ch"]}],
        static, intent, ACTOR,
    )  # fmt: skip
    assert "cycle" in results[0]["error"]["message"]


def test_merge_into_moves_members_children_and_slack_and_drops_the_cluster() -> None:
    static, intent = _board()
    doc = _plan(static)
    out, results = apply_ops(
        doc,
        [
            {"op": "merge_into", "cluster": "lf-u1607", "into": "lf-j1601", "reason": "power entry"},
            {"op": "merge_into", "cluster": "lf-u1602", "into": "lf-u1604"},
        ],
        static,
        intent,
        ACTOR,
    )
    _ok(results)
    by = _by(out)
    assert "lf-u1607" not in by and _refs(by["lf-j1601"]) == ["D1608", "J1601", "U1607"]
    assert by["lf-j1601"]["seed"]["ref"] == "J1601"
    moved = next(m for m in by["lf-j1601"]["members"] if m["ref"] == "U1607")
    assert moved["reason"] == "power entry"
    assert by["lf-u1604"]["member_slack_mm"] == {sym("PWR", "C1622"): 2.0}
    assert results[0]["moved"] == 1 and results[1]["moved"] == 3
    _, results = apply_ops(
        doc, [{"op": "merge_into", "cluster": "blk-ch", "into": "lf-u250"}], static, intent, ACTOR
    )
    assert not results[0]["ok"]  # into a cluster below it
    out, results = apply_ops(
        doc, [{"op": "merge_into", "cluster": "blk-ch", "into": "blk-pwr"}], static, intent, ACTOR
    )
    _ok(results)
    assert _by(out)["lf-u250"]["parent"] == "blk-pwr" and "R1" in _refs(_by(out)["blk-pwr"])


def test_the_batch_is_checked_once_at_the_end_and_the_last_op_on_the_subject_is_named() -> None:
    static, intent = _board()
    doc = _plan(static)
    # mid-batch the leaf has no seed; the end state is valid
    _, results = apply_ops(
        doc,
        [
            {"op": "set", "cluster": "lf-u250", "fields": {"seed": None}},
            {"op": "set", "cluster": "lf-u1604", "fields": {"order": 3}},
            {"op": "set", "cluster": "lf-u250", "fields": {"seed": "C250"}},
        ],
        static,
        intent,
        ACTOR,
    )
    _ok(results)
    _, results = apply_ops(
        doc,
        [
            {"op": "set", "cluster": "lf-u250", "fields": {"kind": "nope"}},
            {"op": "set", "cluster": "lf-u1604", "fields": {"order": 3}},
        ],
        static,
        intent,
        ACTOR,
    )
    assert [r["ok"] for r in results] == [False, True] and "kind" in results[0]["error"]["message"]


def test_an_op_after_a_failed_op_still_reports_and_nothing_is_applied() -> None:
    static, intent = _board()
    doc = _plan(static)
    before = copy.deepcopy(doc)
    out, results = apply_ops(
        doc,
        [{"op": "remove", "cluster": "nope"}, {"op": "set", "cluster": "lf-u250", "fields": {"order": 9}}],
        static,
        intent,
        ACTOR,
    )
    assert [r["ok"] for r in results] == [False, True]
    assert out == model.normalize(before, static)


# --------------------------------------------------------------------------- provenance


def test_edited_clusters_carry_the_actor_and_moved_members_a_reason() -> None:
    static, intent = _board()
    doc = _plan(static)
    out, results = apply_ops(
        doc,
        [
            {
                "op": "move_members",
                "members": ["C1622", "C1602"],
                "to": "lf-u1604",
                "reason": "AVDD12 output cap of U1604",
            }
        ],
        static,
        intent,
        ACTOR,
        at=AT,
    )
    _ok(results)
    by = _by(out)
    for cid in ("lf-u1604", "lf-u1602"):
        assert by[cid]["origin"] == "planner" and by[cid]["edited_by"] == ACTOR
    assert by["lf-u250"]["origin"] == "proposer" and "edited_by" not in by["lf-u250"]
    m = next(m for m in by["lf-u1604"]["members"] if m["ref"] == "C1622")
    assert m == {"id": sym("PWR", "C1622"), "ref": "C1622", "reason": "AVDD12 output cap of U1604"}
    assert by["lf-u1602"]["ties_lost"] == [  # C1622's shared-rail tie is no loss: any IC on the rail
        {
            "id": sym("PWR", "C1602"),
            "ref": "C1602",
            "tie": "PROX-DECAP",
            "via": "sheet",
            "to": "lf-u1604",
        }
    ]
    assert "member_slack_mm" not in by["lf-u1602"]  # the 2 mm was set for its old home
    # moving it back forgets the lost tie (the tie itself is not restored)
    back, results = apply_ops(
        out, [{"op": "move_members", "members": ["C1602"], "to": "lf-u1602"}], static, intent, ACTOR
    )
    _ok(results)
    assert "ties_lost" not in _by(back)["lf-u1602"]
    person, _ = apply_ops(
        doc, [{"op": "set", "cluster": "lf-u250", "fields": {"note": "x"}}], static, intent, "human:ui"
    )
    assert _by(person)["lf-u250"]["origin"] == "person" and _by(person)["lf-u250"]["edited_by"] == "human:ui"


def test_a_tie_kept_when_the_seed_moves_along() -> None:
    static, intent = _board()
    doc = _plan(static)
    out, results = apply_ops(
        doc, [{"op": "move_members", "members": ["U102", "C101"], "to": "lf-u101", "new_seed": "C102"}],
        static, intent, ACTOR,
    )  # fmt: skip
    _ok(results)
    assert "ties_lost" not in _by(out)["lf-u102"]


def test_a_one_part_leaf_can_be_marked_deliberate() -> None:
    static, intent = _board()
    doc = _plan(static)
    assert "lf-u1801" in model.single_part_leaves(doc)
    _, results = apply_ops(
        doc, [{"op": "set", "cluster": "lf-u1801", "fields": {"single": True}}], static, intent, ACTOR
    )
    assert "single_reason" in results[0]["error"]["message"]
    out, results = apply_ops(
        doc,
        [
            {
                "op": "set",
                "cluster": "lf-u1801",
                "fields": {"single": True, "single_reason": "card-edge anchor"},
            }
        ],
        static,
        intent,
        ACTOR,
    )
    _ok(results)
    c = _by(out)["lf-u1801"]
    assert c["single"] is True and c["single_reason"] == "card-edge anchor"
    assert "lf-u1801" not in model.single_part_leaves(out)
    assert out["plan_hash"] == doc["plan_hash"] and model.doc_hash(out) != model.doc_hash(doc)
    grown, results = apply_ops(
        out, [{"op": "move_members", "members": ["R1"], "to": "lf-u1801"}], static, intent, ACTOR
    )
    _ok(results)
    assert "single" not in _by(grown)["lf-u1801"]  # no longer one part: the mark is dropped
    model.validate(grown)


# --------------------------------------------------------------------------- hashes, review, limits


def test_the_doc_hash_covers_labels_and_notes_and_not_status() -> None:
    static, intent = _board()
    doc = _plan(static)
    out, _ = apply_ops(
        doc,
        [{"op": "set", "cluster": "blk-ch", "fields": {"label": "CH1", "note": "n"}}],
        static,
        intent,
        ACTOR,
    )
    assert out["plan_hash"] == doc["plan_hash"] and model.doc_hash(out) != model.doc_hash(doc)
    ran = copy.deepcopy(out)
    ran["clusters"][0]["status"] = "placed"
    ran["progress"] = {"bodies": {}}
    ran["changed"] = {"by": "runner", "at": None, "tool": "assembly_step"}
    assert model.doc_hash(ran) == model.doc_hash(out)
    shuffled = copy.deepcopy(out)
    shuffled["clusters"].reverse()
    assert model.doc_hash(shuffled) == model.doc_hash(out)


def test_reviewed_is_refused_with_its_own_code() -> None:
    static, intent = _board()
    doc = _plan(static)
    _, results = apply_ops(doc, [{"op": "review", "state": "reviewed"}], static, intent, ACTOR)
    assert results[0]["error"]["code"] == "forbidden_review"
    assert "a person sets reviewed in the window" in results[0]["error"]["message"]


def test_a_long_batch_is_one_call_and_deterministic() -> None:
    static, intent = _board()
    doc = _plan(static)
    ops: list[dict[str, Any]] = []
    for i in range(MAX_OPS // 2):
        ops.append({"op": "set", "cluster": "lf-u250", "fields": {"order": i}})
        ops.append({"op": "move_members", "members": ["R1"], "to": "lf-u250" if i % 2 == 0 else "blk-ch"})
    assert len(ops) == MAX_OPS == 200
    a, ra = apply_ops(doc, ops, static, intent, ACTOR, at=AT)
    b, rb = apply_ops(doc, ops, static, intent, ACTOR, at=AT)
    _ok(ra)
    assert model.dumps(a) == model.dumps(b) and ra == rb
    assert _by(a)["lf-u250"]["order"] == 99 and "R1" in _refs(_by(a)["blk-ch"])


# --------------------------------------------------------------------------- a planner's edits, replayed


def test_a_planners_edits_work_in_one_call() -> None:
    """The edits a planner made on a 640-part board through six calls and workarounds, in one call."""
    static, intent = _board()
    doc = _plan(static)
    ops = [
        {"op": "remove", "cluster": "lf-u305"},  # one-part leaf: its part becomes loose in the channel block
        {"op": "move_members", "members": ["U1503"], "to": "lf-u250", "reason": "U250's divider"},
        {"op": "move_members", "members": ["C1622"], "to": "lf-u1604", "reason": "output cap of U1604"},
        {"op": "merge_into", "cluster": "lf-u1607", "into": "lf-j1601", "reason": "power entry"},
        {"op": "set", "cluster": "lf-j1601", "fields": {"domain": "power", "note": "power entry leaf"}},
        {"op": "add", "id": "blk-shared", "kind": "block", "order": 50},
        {"op": "set", "cluster": "blk-shared", "fields": {"domain": "analog", "label": "shared analog"}},
        {"op": "set_parent", "cluster": "lf-u102", "parent": "blk-shared"},
        {"op": "set_parent", "cluster": "lf-u101", "parent": "blk-shared"},
        {"op": "move_members", "members": ["U312"], "to": "blk-shared"},
        {"op": "move_members", "members": ["C101"], "to": "lf-u101", "reason": "cap at U101's COM pin"},
        {"op": "set", "cluster": "lf-u101", "fields": {"member_slack_mm": {"C101": 2.0}}},
        {"op": "set", "cluster": "lf-u1801", "fields": {"single": True, "single_reason": "card-edge anchor"}},
        {"op": "set", "cluster": "blk-ch", "fields": {"label": "CH1", "order": 30}},
        {"op": "set", "cluster": "blk-pwr", "fields": {"label": "Power", "order": 0}},
        {"op": "review", "state": "skipped"},
    ]
    out, results = apply_ops(doc, ops, static, intent, ACTOR, at=AT)
    _ok(results)
    assert results[1]["dissolved"] == ["lf-u1503"] and results[3]["moved"] == 1
    assert results[9]["dissolved"] == ["lf-u312"]
    by = _by(out)
    assert _refs(by["blk-ch"]) == ["R1", "U305"] and _refs(by["lf-u250"]) == ["C250", "U1503", "U250"]
    assert _refs(by["lf-j1601"]) == ["D1608", "J1601", "U1607"] and by["lf-j1601"]["domain"] == "power"
    assert by["blk-shared"]["seed"] is None and _refs(by["blk-shared"]) == ["U312"]
    assert {by["lf-u102"]["parent"], by["lf-u101"]["parent"]} == {"blk-shared"}
    assert _refs(by["lf-u101"]) == ["C101", "U101"] and by["lf-u101"]["member_slack_mm"] == {
        sym("R", "C101"): 2.0
    }
    assert [t["ref"] for t in by["lf-u102"]["ties_lost"]] == ["C101"]
    assert "ties_lost" not in by["lf-u1602"]  # C1622 was tied by a shared rail: no loss
    assert model.single_part_leaves(out) == []
    assert out["review"]["state"] == "skipped" and out["review"]["plan_hash"] == out["plan_hash"]
    assert model.effective_review(out) == "skipped"
    d = diff(doc, out)
    assert d["added"] == ["blk-shared"] and d["removed"] == ["lf-u1503", "lf-u1607", "lf-u305", "lf-u312"]
    model.load_plan(out, static, intent, board_file="b.kicad_pcb")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(
        json.loads(model.dumps_json(out))
    )  # the new fields are in the contract
    bad = copy.deepcopy(out)
    next(c for c in bad["clusters"] if c.get("single"))["single_reason"] = ""
    assert list(Draft202012Validator(schema).iter_errors(json.loads(model.dumps_json(bad))))
    # the same edits, written and read back, give the same file
    again = model.loads(model.dumps(out))
    assert model.dumps(model.normalize(again, static)) == model.dumps(out)


@pytest.mark.parametrize("bad", [{"op": "set", "cluster": "lf-u250", "fields": {"label": "x" * 61}}])
def test_text_limits_are_checked_on_the_op(bad: dict[str, Any]) -> None:
    static, intent = _board()
    _, results = apply_ops(_plan(static), [bad], static, intent, ACTOR)
    assert results[0]["error"]["code"] == "invalid_plan"


def test_remove_hands_the_seed_to_a_parent_that_becomes_a_leaf() -> None:
    static, intent = _board()
    doc = _plan(static)
    ops: list[dict[str, Any]] = [
        {"op": "add", "id": "blk-x", "kind": "block", "children": ["lf-u102"]},
        {"op": "remove", "cluster": "lf-u102"},
    ]
    out, results = apply_ops(doc, ops, static, intent, ACTOR)
    _ok(results)
    x = _by(out)["blk-x"]
    assert _refs(x) == ["C101", "C102", "U102"] and x["seed"]["ref"] == "U102"  # as merge_into does
    out, results = apply_ops(doc, [{"op": "remove", "cluster": "lf-u1604"}], static, intent, ACTOR)
    _ok(results)
    assert _by(out)["blk-pwr"]["seed"] is None  # still a block with children: no seed


def test_a_replaced_plan_keeps_status_and_progress_of_unchanged_clusters() -> None:
    static, _intent = _board()
    old = _plan(static)
    by = _by(old)
    by["lf-u1604"]["status"] = "placed"
    by["lf-u102"]["status"] = "staged"
    by["blk-pwr"]["status"] = "staged"
    body = {"lead": sym("PWR", "U1604"), "frame": [0, 0, 0], "rel": {}}
    old["progress"] = {
        "seed": 7, "log": [{"step_id": "s1"}], "fill": "done",
        "bodies": {"lf-u1604": body, "lf-u102": {"lead": "x"}},
        "attempts": {"stage:lf-u1604": 2, "stage:lf-u102": 1}, "fails": {}, "seeds": {"floor:loose": 3},
    }  # fmt: skip
    new = copy.deepcopy(old)
    new.pop("progress")
    for c in new["clusters"]:
        c["status"] = "todo"
        if c["id"] == "lf-u1604":
            c["id"] = "ldo-avdd"  # renamed, same parts
        if c["id"] == "lf-u102":
            c["members"] = [m for m in c["members"] if m["ref"] != "C102"]  # changed
    restarted = carry_over(old, new)
    nb = _by(new)
    assert nb["ldo-avdd"]["status"] == "placed" and nb["blk-pwr"]["status"] == "staged"
    assert nb["lf-u102"]["status"] == "todo" and restarted == ["lf-u102"]
    prog = new["progress"]
    assert prog["bodies"] == {"ldo-avdd": body} and prog["attempts"] == {"stage:ldo-avdd": 2}
    assert prog["seed"] == 7 and prog["log"] == [{"step_id": "s1"}]
    assert "fill" not in prog  # the loose parts changed (C102 is loose now)
    assert carry_over(None, new) == []


def _placed(doc: dict[str, Any], *ids: str) -> None:
    for c in doc["clusters"]:
        if c["id"] in ids:
            c["status"] = "placed"
    doc["progress"] = {"bodies": {cid: {"lead": cid} for cid in ids}, "held": ["/PWR/X"], "log": []}


def test_a_placed_block_split_differently_starts_over_with_its_children() -> None:
    static, _intent = _board()
    old = _plan(static)
    _placed(old, "blk-ch", "lf-u250", "lf-u305", "lf-u1503", "lf-u102")
    new = copy.deepcopy(old)
    new.pop("progress")
    by = _by(new)
    by["lf-u305"]["members"] += by["lf-u1503"]["members"]  # the same block, its parts split another way
    new["clusters"] = [c for c in new["clusters"] if c["id"] != "lf-u1503"]
    by["lf-u102"]["seed"] = {"id": sym("R", "C101"), "ref": "C101"}  # same parts, another seed
    restarted = carry_over(old, new)
    nb = _by(new)
    assert nb["blk-ch"]["status"] == "todo"  # same parts, but not the same below it: no placed body
    assert nb["lf-u305"]["status"] == "todo" and nb["lf-u250"]["status"] == "placed"
    assert nb["lf-u102"]["status"] == "todo"
    assert restarted == ["blk-ch", "lf-u102", "lf-u1503", "lf-u305"]
    assert new["progress"]["bodies"] == {"lf-u250": {"lead": "lf-u250"}}
    assert new["progress"]["held"] == ["/PWR/X"]  # holds stay


def test_nested_clusters_with_the_same_parts_pair_inner_with_inner() -> None:
    static, _intent = _board()
    old = _plan(static)
    old["clusters"].append(
        {**_by(old)["lf-u312"], "id": "blk-312", "kind": "block", "seed": None, "members": [], "order": 49}
    )
    _by(old)["lf-u312"]["parent"] = "blk-312"
    _placed(old, "blk-312", "lf-u312")
    new = copy.deepcopy(old)
    new.pop("progress")
    _by(new)["blk-312"]["id"] = "outer"
    _by(new)["lf-u312"]["parent"] = "outer"
    restarted = carry_over(old, new)
    nb = _by(new)
    assert restarted == [] and nb["outer"]["status"] == nb["lf-u312"]["status"] == "placed"
    assert set(new["progress"]["bodies"]) == {"outer", "lf-u312"}
    flat = copy.deepcopy(old)  # the block dropped: the leaf with the same parts pairs with the old leaf
    flat["clusters"] = [c for c in flat["clusters"] if c["id"] != "blk-312"]
    _by(flat)["lf-u312"]["parent"] = None
    assert carry_over(old, flat) == ["blk-312"] and _by(flat)["lf-u312"]["status"] == "placed"


# --------------------------------------------------------------------------- plan editor


def _person_leaf() -> tuple[Any, Any, dict[str, Any]]:
    static, intent = _board()
    doc, results = apply_ops(
        _plan(static), [{"op": "set", "cluster": "lf-u102", "fields": {"label": "mine"}}], static, intent,
        "human:ui", protect_person=False,
    )  # fmt: skip
    _ok(results)
    return static, intent, doc


def test_a_persons_cluster_is_guarded_from_others() -> None:
    static, intent, doc = _person_leaf()
    move = [{"op": "move_members", "members": ["C101"], "to": "lf-u101"}]
    out, results = apply_ops(doc, move, static, intent, ACTOR, protect_person=True)
    assert results[0]["error"]["code"] == "person_cluster" and out == model.normalize(doc, static)
    out, results = apply_ops(doc, move, static, intent, ACTOR)  # override_person
    _ok(results)
    assert _by(out)["lf-u102"]["origin"] == "planner"


def test_a_child_may_be_added_under_a_persons_block() -> None:
    static, intent = _board()
    doc, results = apply_ops(
        _plan(static), [{"op": "set", "cluster": "blk-ch", "fields": {"label": "mine"}}], static, intent,
        "human:ui",
    )  # fmt: skip
    _ok(results)
    ops = [
        {"op": "move_members", "members": ["U312"], "to": None},
        {
            "op": "add",
            "id": "lf-new",
            "parent": "blk-ch",
            "kind": "digital",
            "members": ["U312"],
            "seed": "U312",
        },  # fmt: skip
    ]
    _, results = apply_ops(doc, ops, static, intent, ACTOR, protect_person=True)
    _ok(results)


def test_auto_seed_seeds_a_leaf_without_one() -> None:
    static, intent = _board()
    ops = [
        {"op": "move_members", "members": ["U312"], "to": None},
        {"op": "add", "id": "g1", "kind": "block", "members": ["U312"]},
    ]
    _, results = apply_ops(_plan(static), ops, static, intent, "human:ui")
    assert results[1]["error"]["code"] == "invalid_plan"
    out, results = apply_ops(_plan(static), ops, static, intent, "human:ui", auto_seed=True)
    _ok(results)
    assert results[1]["seeded"] == ["g1"] and _by(out)["g1"]["seed"]["ref"] == "U312"


def test_set_unassigned_marks_loose_parts_and_a_move_drops_the_mark() -> None:
    static, intent = _board()
    doc = _plan(static)
    mark = {"op": "set_unassigned", "members": ["U1801"], "ok": True, "reason": "edge"}
    _, results = apply_ops(doc, [mark], static, intent, "human:ui")
    assert "move it to the pool first" in results[0]["error"]["message"]
    loose, results = apply_ops(
        doc, [{"op": "move_members", "members": ["U1801"], "to": None}], static, intent, "human:ui"
    )
    _ok(results)
    loose["review"] = {"state": "reviewed", "by": "p", "at": AT, "plan_hash": loose["plan_hash"]}
    marked, results = apply_ops(loose, [mark], static, intent, "human:ui")
    _ok(results)
    assert marked["unassigned_ok"][0]["reason"] == "edge"
    assert model.effective_review(marked) == "reviewed"
    out, results = apply_ops(
        marked, [{"op": "move_members", "members": ["U1801"], "to": "lf-u101"}], static, intent, "human:ui"
    )
    _ok(results)
    assert results[0]["unassigned_dropped"] == ["U1801"] and "unassigned_ok" not in out
