"""A plan the planner authors in one call: the spec checked as a whole, refs resolved, unassigned parts
reported, and the fill forming leaves only inside the planner's groups."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

from copperlint.core.model import BoardStatic
from copperlint.intent.assembly import model
from copperlint.intent.assembly.author import MAX_ERRORS, MAX_GROUPS, SPEC_TEXT_MAX, SpecError, author
from copperlint.intent.assembly.params import DEFAULT, Params
from copperlint.intent.assembly.ties import Fill, Group, Leaf, Tie, TieSet

from .boards import build, cap, ic, res, sym
from .test_pin_ties import ldo, ldo_parts, load
from .test_plan_ops import _board

SCHEMA = Path(__file__).resolve().parents[3] / "schemas" / "assembly.schema.json"
ACTOR = "agent:claude-code-1a2b3c4d"

SPEC = """
order: [blk-pwr, blk-ch, blk-shared]
groups:
  - id: blk-pwr
    label: Power
    kind: power
    domain: power
    order: [ldo1, entry]
    members: [U1602, C1602, C1622]
    children:
      - id: ldo1
        label: LDO +15V to AVDD
        kind: power
        seed: U1604
        members: [U1604, {ref: C1604, reason: output cap}]
        member_slack: {C1604: 2.0}
      - id: entry
        label: power entry
        leaf: true
        members: [J1601, D1608, U1607]
  - id: blk-ch
    label: CH1
    kind: block
    domain: analog
    members: [R1, U305]
    children:
      - {id: amp, kind: analog_fe, seed: U250, members: [U250, C250, U1503]}
  - id: blk-shared
    label: shared analog
    order: [u102, u101]
    members: [U312]
    children:
      - {id: u102, seed: U102, members: [U102, C102]}
      - {id: u101, seed: U101, members: [U101, C101], note: COM cap per schematic}
  - id: card-edge
    single: {reason: card-edge anchor}
    members: [U1801]
unassigned_ok: []
"""


def _by(doc: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {c["id"]: c for c in doc["clusters"]}


def _refs(c: Mapping[str, Any]) -> list[str]:
    return sorted(m["ref"] for m in c["members"])


def _row(static: BoardStatic, ref: str) -> int:
    return next(i for i, f in enumerate(static.footprints) if f.ref == ref)


def _no_fill(*_: Any) -> Fill:
    return Fill((), (), (), TieSet((), (), ()))


def test_a_spec_becomes_the_whole_plan_in_one_call() -> None:
    static, intent = _board()
    out = author(SPEC, static, {}, intent, DEFAULT, board_file="b.kicad_pcb", actor=ACTOR, fill_fn=_no_fill)
    by = _by(out.doc)
    roots = sorted((c["order"], c["id"]) for c in out.doc["clusters"] if c["parent"] is None)
    assert [cid for _, cid in roots] == ["blk-pwr", "blk-ch", "blk-shared", "card-edge"]
    assert by["ldo1"]["order"] < by["entry"]["order"] and by["ldo1"]["parent"] == "blk-pwr"
    assert by["ldo1"]["seed"]["ref"] == "U1604" and by["ldo1"]["label"] == "LDO +15V to AVDD"
    assert by["ldo1"]["member_slack_mm"] == {sym("PWR", "C1604"): 2.0}
    assert next(m for m in by["ldo1"]["members"] if m["ref"] == "C1604")["reason"] == "output cap"
    assert by["entry"]["seed"]["ref"] == "U1607"  # no seed named: an IC before a connector or diode
    assert by["blk-pwr"]["seed"] is None and _refs(by["blk-pwr"]) == ["C1602", "C1622", "U1602"]
    assert by["card-edge"]["single"] is True and by["card-edge"]["single_reason"] == "card-edge anchor"
    assert {c["origin"] for c in out.doc["clusters"]} == {"planner"}
    assert {c["edited_by"] for c in out.doc["clusters"]} == {ACTOR}
    assert out.unassigned == [] and out.accepted == 0
    assert out.doc["review"]["state"] == "none" and out.doc["changed"]["by"] == ACTOR
    model.load_plan(out.doc, static, intent, board_file="b.kicad_pcb")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(json.loads(model.dumps_json(out.doc)))
    as_object = author(
        yaml.safe_load(SPEC),
        static,
        {},
        intent,
        DEFAULT,
        board_file="b.kicad_pcb",
        actor=ACTOR,
        fill_fn=_no_fill,
    )
    assert model.dumps(as_object.doc) == model.dumps(out.doc)  # YAML text or object, byte for byte


def test_parts_no_group_names_stay_loose_and_are_reported() -> None:
    static, intent = _board()
    spec = yaml.safe_load(SPEC)
    spec["groups"] = [g for g in spec["groups"] if g["id"] != "blk-shared"]
    spec["order"] = ["blk-pwr", "blk-ch"]
    spec["unassigned_ok"] = [{"ref": "U312", "reason": "placed by hand"}, "C102"]
    out = author(spec, static, {}, intent, DEFAULT, board_file="b.kicad_pcb", actor=ACTOR, fill_fn=_no_fill)
    assert out.unassigned == ["C101", "U101", "U102"] and out.accepted == 2
    held = {m["ref"] for c in out.doc["clusters"] for m in c["members"]}
    assert not held & {"C101", "C102", "U101", "U102", "U312"}
    assert out.doc["unassigned_ok"] == [
        {"id": sym("R", "C102"), "ref": "C102"},
        {"id": sym("R", "U312"), "ref": "U312", "reason": "placed by hand"},
    ]
    assert model.doc_hash(out.doc) != model.doc_hash({**out.doc, "unassigned_ok": []})
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(json.loads(model.dumps_json(out.doc)))


def test_every_problem_in_the_spec_is_reported_together() -> None:
    static, intent = _board()
    spec = yaml.safe_load(SPEC)
    spec["groups"][0]["members"] += ["U250", "Z99"]  # U250 is also in amp; Z99 is no part
    spec["groups"][1]["colour"] = "red"
    spec["groups"][1]["children"][0]["kind"] = "teapot"
    spec["groups"].append({"id": "blk-pwr", "members": ["C102"]})
    spec["groups"].append({"id": "empty"})
    spec["order"].append("nope")
    spec["groups"][3]["single"] = True  # no reason
    with pytest.raises(SpecError) as info:
        author(spec, static, {}, intent, DEFAULT, board_file="b.kicad_pcb", actor=ACTOR, fill_fn=_no_fill)
    got = {(e["path"], e["code"]) for e in info.value.errors}
    assert ("groups[0].members[4]", "unknown_component") in got
    assert ("groups[1].children[0].members[0]", "invalid_plan") in got  # U250 named twice
    assert ("groups[1].colour", "invalid_plan") in got
    assert ("groups[1].children[0].kind", "invalid_plan") in got
    assert ("groups[4].id", "invalid_plan") in got  # duplicate id
    assert ("groups[5]", "invalid_plan") in got  # no members, no children
    assert ("order[3]", "invalid_plan") in got
    assert ("groups[3].single", "invalid_plan") in got
    twice = next(e for e in info.value.errors if e["path"] == "groups[1].children[0].members[0]")
    assert "groups[0].members[3]" in twice["message"]
    with pytest.raises(SpecError):
        author("groups: [", static, {}, intent, DEFAULT, board_file="b", actor=ACTOR)
    with pytest.raises(SpecError):
        author("x" * (SPEC_TEXT_MAX + 1), static, {}, intent, DEFAULT, board_file="b", actor=ACTOR)


class _Fill:
    """A stand-in for ``ties.fill_leaves``: records the groups it was offered, returns the given fill."""

    def __init__(self, make: Any) -> None:
        self.make = make
        self.groups: list[Group] = []

    def __call__(
        self,
        static: BoardStatic,
        facts: Mapping[str, Any],
        intent: Mapping[str, Any],
        params: Params,
        groups: Sequence[Group] | None = None,
    ) -> Fill:
        self.groups = list(groups or [])
        leaves, lost = self.make(static)
        return Fill(tuple(leaves), tuple(lost), ("a note from the fill",), TieSet((), (), ()))


def _tie(st: BoardStatic, sat: str, seed: str, rule: str = "PROX-DECAP", via: str = "sheet") -> Tie:
    return Tie(_row(st, sat), _row(st, seed), rule, via, 0)


def test_the_fill_places_a_blocks_own_parts_only_inside_that_block() -> None:
    static, intent = _board()

    def make(st: BoardStatic) -> tuple[list[Leaf], list[Tie]]:
        r = lambda ref: _row(st, ref)  # noqa: E731
        leaves = [
            Leaf("blk-pwr", r("U1602"), (_tie(st, "C1622", "U1602"),)),
            Leaf("blk-pwr", r("U1604"), (_tie(st, "C1602", "U1604", "PWR-LDO-CAP", "regulator_pin:OUT"),)),
            Leaf("blk-pwr", r("C1602"), (Tie(r("U250"), r("C1602"), "X", "sheet", 0),)),  # U250 is the amp's
            Leaf("blk-ch", r("U1604"), (_tie(st, "R1", "U1604"),)),  # U1604 is not in blk-ch
            Leaf("blk-ch", r("U250"), (_tie(st, "U305", "U250", "PROX-DECAP", "dedicated_pin:VREF"),)),
        ]
        lost = [
            Tie(r("C1622"), r("U1604"), "PROX-DECAP", "sheet", 1, lost=True, to=r("U1602")),
            Tie(r("C1602"), r("U1602"), "PROX-DECAP", "shared_rail", 2, lost=True, to=r("U1604")),
        ]
        return leaves, lost

    fill = _Fill(make)
    out = author(SPEC, static, {}, intent, DEFAULT, board_file="b.kicad_pcb", actor=ACTOR, fill_fn=fill)
    offered = {g.id: g for g in fill.groups}
    assert set(offered) == {"blk-pwr", "blk-ch", "blk-shared"}  # blocks with own members; leaves are not
    own = frozenset(_row(static, x) for x in ("U1602", "C1602", "C1622"))
    leaf_rows = frozenset(_row(static, x) for x in ("U1604", "C1604", "J1601", "D1608", "U1607"))
    assert offered["blk-pwr"].members == own | leaf_rows  # own members plain, the leaves' members pinned
    assert offered["blk-pwr"].pinned == leaf_rows
    by = _by(out.doc)
    leaf = by["blk-pwr.U1602"]
    assert leaf["origin"] == "fill" and leaf["parent"] == "blk-pwr" and leaf["seed"]["ref"] == "U1602"
    assert _refs(leaf) == ["C1622", "U1602"] and leaf["order"] > by["entry"]["order"]
    assert leaf["kind"] == "power" and leaf["domain"] == "power"  # from its block
    m = next(m for m in leaf["members"] if m["ref"] == "C1622")
    assert m["tie"] == "PROX-DECAP" and m["via"] == "sheet"
    assert _refs(by["ldo1"]) == ["C1602", "C1604", "U1604"] and by["ldo1"]["origin"] == "planner"
    assert _refs(by["amp"]) == ["C250", "U1503", "U250", "U305"] and _refs(by["blk-ch"]) == ["R1"]
    assert by["blk-pwr"]["members"] == []
    assert by["ldo1"]["ties_lost"] == [
        {
            "id": sym("PWR", "C1622"),
            "ref": "C1622",
            "tie": "PROX-DECAP",
            "via": "sheet",
            "to": "blk-pwr.U1602",
        }
    ]
    assert out.filled == {"leaves": 1, "parts": 4}
    codes = [w["code"] for w in out.warnings]
    assert codes == ["ties_lost", "shared_rail", "fill_rejected", "fill_note"]  # one per code
    assert out.warnings[2] == {"code": "fill_rejected", "count": 2, "detail": "blk-pwr: C1602"}
    assert "ties_lost" not in leaf  # a shared-rail loss is counted, not a lost tie
    assert out.warnings[1]["detail"].startswith("1 shared-rail decap(s) given to another IC")
    rep = out.report
    assert {"code": "fill_note", "detail": "a note from the fill"} in rep["warnings"]
    assert [w["detail"] for w in rep["warnings"] if w["code"] == "fill_rejected"] == [
        "blk-pwr: C1602",
        "blk-ch: U1604",
    ]  # every warning, uncut, in the report
    leaves = {lf["leaf"]: lf for lf in rep["leaves"]}
    assert leaves["ldo1"] == {
        "leaf": "ldo1",
        "block": "blk-pwr",
        "seed": "U1604",
        "new": False,
        "add": [
            {"ref": "C1602", "rule": "PWR-LDO-CAP", "via": "regulator_pin:OUT", "on": None}
        ],  # no rail shared but ground
    }
    assert leaves["blk-pwr.U1602"]["new"] and [a["ref"] for a in leaves["blk-pwr.U1602"]["add"]] == ["C1622"]
    assert leaves["blk-pwr.U1602"]["add"][0]["on"] == "AVDD12"  # the rail both share
    assert rep["lost"] == [
        {
            "ref": "C1622", "block": "blk-pwr", "master": "U1604", "rule": "PROX-DECAP", "via": "sheet",
            "why": "precedence", "in": "blk-pwr.U1602", "master_in": "ldo1",
        }
    ]  # fmt: skip
    loose = {blk["block"]: blk["parts"] for blk in rep["loose"]}
    assert loose["blk-ch"] == [{"ref": "R1", "why": "rejected", "detail": "the leaf of U1604"}]
    assert loose["blk-shared"] == [{"ref": "U312", "why": "no_tie"}]
    assert rep["summary"] == {
        "fill": True, "parts": 4, "leaves": 3, "new_leaves": 1, "lost": {"precedence": 1}, "shared_rail": 1,
        "split": 0, "loose": {"no_tie": 1, "rejected": 1}, "mirrors": 0, "warnings": 5, "unassigned": 0,
    }  # fmt: skip
    for lf in rep["leaves"]:  # the report says what the plan holds
        tied = {m["ref"] for m in by[lf["leaf"]]["members"] if m.get("tie")}
        assert {a["ref"] for a in lf["add"]} == tied
    model.load_plan(out.doc, static, intent, board_file="b.kicad_pcb")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(json.loads(model.dumps_json(out.doc)))
    off = author(
        SPEC, static, {}, intent, DEFAULT, board_file="b.kicad_pcb", actor=ACTOR, fill=False, fill_fn=fill
    )
    assert "blk-pwr.U1602" not in _by(off.doc) and "leaves" not in off.report
    assert off.report["summary"]["fill"] is False


def test_the_real_fill_gathers_support_parts_under_their_ic_inside_the_block() -> None:
    parts = [ldo(), *ldo_parts(), load("U2", "VOUT", "B"), cap("C9", "VOUT", sheet="B")]
    static, facts, intent = build(parts)
    spec = {
        "order": ["blk-pwr", "blk-load"],
        "groups": [
            {
                "id": "blk-pwr",
                "kind": "power",
                "members": ["C1", "C2", "R1", "R2", "R3", "R4"],
                "children": [{"id": "ldo", "seed": "U1", "members": ["U1", "C3"]}],
            },
            {"id": "blk-load", "members": ["C9"], "children": [{"id": "load", "members": ["U2"]}]},
        ],
    }
    out = author(spec, static, facts, intent, DEFAULT, board_file="b", actor=ACTOR)
    by = _by(out.doc)
    assert {"C1", "C2", "R1", "R2", "U1", "C3"} <= set(_refs(by["ldo"])) and "C9" not in _refs(by["ldo"])
    assert by["ldo"]["origin"] == "planner"
    moved = [m for m in by["ldo"]["members"] if m["ref"] not in ("U1", "C3")]
    assert moved and all(m.get("via") and m.get("tie") for m in moved)  # each says why
    assert next(m for m in by["ldo"]["members"] if m["ref"] == "C3").get("tie") is None  # pinned: untouched
    assert set(_refs(by["blk-pwr"])) == {"C1", "C2", "R1", "R2", "R3", "R4"} - {m["ref"] for m in moved}
    assert "C9" in _refs(by["load"]) or "C9" in _refs(by["blk-load"])  # never across the block boundary
    again = author(spec, static, facts, intent, DEFAULT, board_file="b", actor=ACTOR)
    assert model.dumps(again.doc) == model.dumps(out.doc) and again.report == out.report


def test_a_leaf_without_a_seed_prefers_a_held_part_then_an_ic_over_a_passive() -> None:
    static, intent = _board()
    spec = {
        "groups": [
            {"id": "ldo", "label": "LDO", "members": ["C1604", "U1604"]},
            {"id": "b", "seed": "C1602", "members": ["U1602", "C1602"]},
            {"id": "held", "members": ["C101", "U101"]},
            {"id": "caps", "members": ["C102", "C250"]},
        ]
    }
    fill = _Fill(lambda st: ([], []))
    held = frozenset({_row(static, "C101")})
    out = author(spec, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR, fill_fn=fill, held=held)
    by = _by(out.doc)
    assert by["ldo"]["seed"]["ref"] == "U1604"  # an IC over the passive listed first
    assert by["b"]["seed"]["ref"] == "C1602"  # a seed the spec names is kept
    assert by["held"]["seed"]["ref"] == "C101"  # a locked or held part first
    assert by["caps"]["seed"]["ref"] == "C102"  # only passives: the first, with a warning
    assert out.warnings == [{"code": "passive_seed", "count": 2, "detail": "held: C101"}]
    assert by["ldo"]["label"] == "LDO"  # a label the planner wrote is kept on a leaf
    assert fill.groups == []  # leaves are not offered to the fill


def test_a_leaf_marked_single_takes_nothing_from_the_fill() -> None:
    static, intent = _board()
    spec = yaml.safe_load(SPEC)
    spec["groups"][0]["children"].append(
        {"id": "only", "single": True, "single_reason": "alone by design", "members": ["U250"]}
    )
    spec["groups"][1]["children"][0]["members"].remove("U250")
    spec["groups"][1]["children"][0]["seed"] = "C250"
    fill = _Fill(lambda st: ([], []))
    author(spec, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR, fill_fn=fill)
    pwr = next(g for g in fill.groups if g.id == "blk-pwr")
    assert _row(static, "U250") not in pwr.members  # not even as a seed


def test_a_640_part_board_fits_one_call() -> None:
    parts = []
    for i in range(80):
        sheet = f"S{i // 10}"
        parts.append(ic(f"U{i + 1}", [f"V{i}"], sheet=sheet))
        parts += [cap(f"C{8 * i + k}", f"V{i}", sheet=sheet) for k in range(1, 6)]
        parts += [res(f"R{8 * i + k}", f"N{i}", "GND", sheet=sheet) for k in range(1, 3)]
    static, facts, intent = build(parts)
    assert len(static.footprints) == 640
    groups = []
    for s in range(8):
        kids = []
        for i in range(10 * s, 10 * s + 10):
            refs = [
                f"U{i + 1}",
                *(f"C{8 * i + k}" for k in range(1, 6)),
                *(f"R{8 * i + k}" for k in range(1, 3)),
            ]
            kids.append({"id": f"u{i + 1}", "seed": f"U{i + 1}", "members": refs, "note": "x" * 60})
        groups.append({"id": f"blk-{s}", "label": f"sheet {s}", "kind": "block", "children": kids})
    text = yaml.safe_dump({"order": [g["id"] for g in groups], "groups": groups}, sort_keys=False)
    compact = json.dumps({"groups": groups}, separators=(",", ":"))
    assert len(text) < SPEC_TEXT_MAX and len(compact) < 100_000
    out = author(text, static, facts, intent, DEFAULT, board_file="b", actor=ACTOR, fill_fn=_no_fill)
    assert out.unassigned == [] and len(out.doc["clusters"]) == 88


def test_yaml_anchors_aliases_and_deep_nesting_are_refused() -> None:
    static, intent = _board()
    laughs = 'a: &a ["x","x","x","x","x","x","x","x","x"]\nb: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a]\ngroups: [*b]\n'
    for text in (laughs, "groups:\n  - &g {id: a, members: [U250]}\n", "[" * 5000 + "]" * 5000):
        with pytest.raises(SpecError) as info:
            author(text, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR, fill_fn=_no_fill)
        assert info.value.errors[0]["code"] == "invalid_plan"
        assert len(info.value.errors[0]["message"]) <= 300


def test_the_check_is_bounded_and_quotes_little() -> None:
    static, intent = _board()
    deep: dict[str, Any] = {"id": "g0", "members": ["U250"]}
    for i in range(1, 3000):  # far deeper than the plan allows, as an object (no YAML limit)
        deep = {"id": f"g{i}", "children": [deep]}
    with pytest.raises(SpecError) as info:
        author({"groups": [deep]}, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR)
    assert any("nest at most" in e["message"] for e in info.value.errors)
    many = {"groups": [{"id": "a", "members": [f"Z{i}" for i in range(5000)]}]}
    with pytest.raises(SpecError) as info:
        author(many, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR)
    assert len(info.value.errors) == MAX_ERRORS and info.value.stopped  # stops instead of trimming
    groups = [{"id": f"g{i}", "members": []} for i in range(MAX_GROUPS + 5)]
    with pytest.raises(SpecError) as info:
        author({"groups": groups}, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR)
    assert any(f"more than {MAX_GROUPS} groups" in e["message"] for e in info.value.errors)
    huge = "x" * 100_000
    spec = {"groups": [{"id": huge, "members": [huge]}, {"id": "b", huge: 1, "members": [[huge] * 50]}]}
    with pytest.raises(SpecError) as info:
        author(spec, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR)
    assert all(len(e["path"]) <= 80 and len(e["message"]) <= 300 for e in info.value.errors)


def test_notes_up_to_1000_characters_labels_cut_with_a_warning() -> None:
    static, intent = _board()
    spec = yaml.safe_load(SPEC)
    cited = "VOUT ripple below 10 mV per datasheet section 8.2.3; " * 10  # 540 characters
    spec["groups"][0]["note"] = cited
    spec["groups"][1]["label"] = "CH1 analog front end with the input protection and the anti-alias filter"
    out = author(spec, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR, fill_fn=_no_fill)
    by = _by(out.doc)
    assert by["blk-pwr"]["note"] == cited and len(by["blk-ch"]["label"]) == model.LABEL_MAX
    assert {"code": "label_cut", "count": 1, "detail": "blk-ch: cut to 60 characters"} in out.warnings
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(json.loads(model.dumps_json(out.doc)))
    model.load_plan(out.doc, static, intent, board_file="b")
    spec["groups"][0]["note"] = "x" * (model.NOTE_MAX + 1)
    spec["groups"][2]["label"] = 5
    spec["groups"][3]["note"] = ["a"]
    with pytest.raises(SpecError) as info:
        author(spec, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR, fill_fn=_no_fill)
    got = {(e["path"], e["message"]) for e in info.value.errors}
    assert got == {
        ("groups[0].note", "longer than 1000 characters (1001)"),
        ("groups[2].label", "must be text"),
        ("groups[3].note", "must be text"),
    }
    bad = json.loads(model.dumps_json(out.doc))
    bad["clusters"][0]["label"] = "y" * (model.LABEL_MAX + 1)
    with pytest.raises(model.PlanError):  # the model checks what the schema checks
        model.validate(bad)


def _many_decaps(n: int) -> list[Any]:
    rails = ["+3V3", "+1V8", "+2V5", "+5V"]
    return [ic("U1", rails), ic("U9", ["+12V"]), *(cap(f"C{i}", rails[i % 4]) for i in range(1, n + 1))]


@pytest.mark.parametrize("planner_leaf", [True, False])
def test_the_fill_keeps_every_leaf_within_the_leaf_limit(planner_leaf: bool) -> None:
    static, facts, intent = build(_many_decaps(20))
    caps = [f"C{i}" for i in range(1, 21)]
    if planner_leaf:  # the fill adds to the planner's leaf of U1
        kids = [{"id": "u1", "seed": "U1", "members": ["U1"]}, {"id": "u9", "members": ["U9"]}]
        spec = {"groups": [{"id": "blk", "members": caps, "children": kids}]}
        core = "u1"
    else:  # the fill forms U1's leaf itself
        kids = [{"id": "u9", "members": ["U9"]}]
        spec = {"groups": [{"id": "blk", "members": ["U1", *caps], "children": kids}]}
        core = "blk.U1"
    out = author(spec, static, facts, intent, DEFAULT, board_file="b", actor=ACTOR)
    by = _by(out.doc)
    assert len(by[core]["members"]) == 12 and "U1" in _refs(by[core])
    note = f"split from {core}: over the leaf limit of 12 parts"
    sats = [c for c in out.doc["clusters"] if c["note"] == note]
    assert sats and all(c["parent"] == "blk" and c["origin"] == "fill" for c in sats)
    assert all(len(c["members"]) <= 12 for c in out.doc["clusters"])
    held = {r for c in [by[core], *sats] for r in _refs(c)}
    assert held == {"U1", *caps} and by["blk"]["members"] == []  # every decap still in a leaf of its IC
    assert all(len({int(r[1:]) % 4 for r in _refs(c)}) == 1 for c in sats)  # one rail per satellite
    rep = out.report
    assert rep["summary"]["split"] == 20 - 11
    split = [lf for lf in rep["leaves"] if lf.get("split_from") == core]
    assert {lf["leaf"] for lf in split} == {c["id"] for c in sats}
    again = author(spec, static, facts, intent, DEFAULT, board_file="b", actor=ACTOR)
    assert model.dumps(again.doc) == model.dumps(out.doc) and again.report == out.report


def test_the_fill_leaves_a_leaf_within_the_limit_whole() -> None:
    static, facts, intent = build(_many_decaps(11))
    caps = [f"C{i}" for i in range(1, 12)]
    kids = [{"id": "u1", "seed": "U1", "members": ["U1"]}, {"id": "u9", "members": ["U9"]}]
    out = author(
        {"groups": [{"id": "blk", "members": caps, "children": kids}]},
        static, facts, intent, DEFAULT, board_file="b", actor=ACTOR,
    )  # fmt: skip
    by = _by(out.doc)
    assert _refs(by["u1"]) == sorted(["U1", *caps]) and out.report["summary"]["split"] == 0
    assert not any(c["note"].startswith("split from") for c in out.doc["clusters"])


def test_an_untrusted_placement_does_not_pick_a_held_part_as_seed() -> None:
    """With ``placement: untrusted`` a part's being held (or locked) where it was found says nothing of its
    role: the seed is chosen as if nothing were held, and the plan carries the option."""
    static, intent = _board()
    spec = {"groups": [{"id": "held", "members": ["C101", "U101"]}], "params": {"placement": "untrusted"}}
    fill = _Fill(lambda st: ([], []))
    held = frozenset({_row(static, "C101")})
    out = author(spec, static, {}, intent, DEFAULT, board_file="b", actor=ACTOR, fill_fn=fill, held=held)
    assert _by(out.doc)["held"]["seed"]["ref"] == "U101"
    assert out.doc["params"]["placement"] == "untrusted"
