"""Mirror groups in a planner spec: copies by sheet instance, offset and map; every unmapped part reported."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

from copperlint.core.model import BoardStatic, Footprint
from copperlint.intent.assembly import model
from copperlint.intent.assembly.author import MAX_ERRORS, SpecError, author
from copperlint.intent.assembly.params import DEFAULT

from .boards import build, cap, ic, res

SCHEMA = Path(__file__).resolve().parents[3] / "schemas" / "assembly.schema.json"
ACTOR = "agent:claude-code-1a2b3c4d"
INSTANCES = {"CH1": "aaaa", "CH2": "bbbb", "CH3": "eeee"}
"""Three instances of one channel sheet (each with a Logic sub-sheet ``cccc``)."""


def _at(
    fp: Footprint, inst: str | None, sym: str, *, sub: bool = False, value: str | None = None
) -> Footprint:
    """``fp`` placed in a sheet instance (``None``: the root sheet) with the symbol UUID ``sym``."""
    fields = dict(fp.fields)
    if inst is None:
        path = f"/{sym}"
        fields.update(Sheetname="/", Sheetfile="root.kicad_sch")
    else:
        segs = [INSTANCES[inst], *(["cccc"] if sub else [])]
        path = "/" + "/".join([*segs, sym])
        fields["Sheetname"] = f"/{inst}/Logic/" if sub else f"/{inst}/"
        fields["Sheetfile"] = "logic.kicad_sch" if sub else "chan.kicad_sch"
    if value is not None:
        fields["Value"] = value
    return replace(fp, symbol_path=path, fields=tuple(sorted(fields.items())))


def _channel(inst: str, base: int) -> list[Footprint]:
    n = lambda k: base + k  # noqa: E731
    v = f"V{inst}"
    return [
        _at(ic(f"U{n(1)}", [v], [f"S{inst}"]), inst, "s-u1", value="AMP"),
        _at(cap(f"C{n(1)}", v), inst, "s-c1"),
        _at(res(f"R{n(1)}", f"S{inst}", "GND"), inst, "s-r1"),
        _at(ic(f"U{n(2)}", [v]), inst, "s-u2", sub=True, value="LOGIC"),
        _at(cap(f"C{n(2)}", v), inst, "s-c2", sub=True),
    ]


def _board(three: bool = True) -> tuple[BoardStatic, dict[str, Any], dict[str, Any]]:
    parts = [*_channel("CH1", 0), *_channel("CH2", 100)]
    if three:
        parts += _channel("CH3", 200)
    parts += [
        _at(ic("U50", ["VCH1"]), None, "s-u50"),
        _at(ic("U60", ["VA"]), "CH1", "s-u60", value="ADC"),  # stand-ins for a single-instance ADC sheet
        _at(res("R60", "A1", "GND", value="1k"), "CH1", "s-r60"),
        _at(ic("U61", ["VA"]), "CH1", "s-u61", value="ADC"),
        _at(res("R62", "A2", "GND", value="1k"), "CH1", "s-r62"),
        _at(res("R63", "A3", "GND", value="4k7"), "CH1", "s-r63"),
    ]
    return build(parts)


CH1 = {
    "id": "ch1",
    "label": "CH1 channel",
    "kind": "block",
    "domain": "analog",
    "note": "CH1 core per the design notes",
    "order": ["ch1_amp", "logic"],
    "members": [{"ref": "R1", "reason": "series R at the CH1 amp"}],
    "children": [
        {
            "id": "ch1_amp",
            "label": "CH1 amp",
            "seed": "U1",
            "members": ["U1", "C1"],
            "member_slack": {"C1": 2.0},
        },
        {"id": "logic", "region": "rg1", "members": ["U2", "C2"]},
    ],
}


def _spec(*mirrors: dict[str, Any], ch1: dict[str, Any] | None = None) -> dict[str, Any]:
    region = {"id": "rg1", "domain": "analog", "polygon_mm": [[0, 0], [10, 0], [10, 10], [0, 10]]}
    return {"order": ["ch1"], "groups": [ch1 or CH1, *mirrors], "regions": [region]}


def _by(doc: Any) -> dict[str, Any]:
    return {c["id"]: c for c in doc["clusters"]}


def _run(spec: Any, three: bool = True) -> Any:
    static, facts, intent = _board(three)
    return author(spec, static, facts, intent, DEFAULT, board_file="b", actor=ACTOR)


def _errors(spec: Any, three: bool = True) -> list[dict[str, str]]:
    with pytest.raises(SpecError) as info:
        _run(spec, three)
    return info.value.errors


def test_a_mirror_by_sheet_instance_equals_the_hand_written_copy() -> None:
    mirror = {
        "id": "ch2",
        "mirror": {
            "of": "ch1",
            "sheet": "CH2",
            "rename": {"CH1": "CH2"},
            "geometry": "mirror about the y axis",
        },
        "order": 20,
    }
    out = _run(_spec(mirror))
    by = _by(out.doc)
    assert set(by) >= {"ch2", "ch2_amp", "ch2.logic"}  # source id at the start replaced, else prefixed
    assert sorted(m["ref"] for m in by["ch2_amp"]["members"]) == ["C101", "U101"]
    assert by["ch2_amp"]["seed"]["ref"] == "U101" and by["ch2_amp"]["label"] == "CH2 amp"
    assert by["ch2_amp"]["member_slack_mm"] == {by["ch2_amp"]["members"][0]["id"]: 2.0}
    assert sorted(m["ref"] for m in by["ch2.logic"]["members"]) == ["C102", "U102"]  # the sub-sheet too
    assert by["ch2"]["members"] == [{"id": by["ch2"]["members"][0]["id"], "ref": "R101",
                                    "reason": "series R at the CH1 amp"}]  # fmt: skip
    assert by["ch2"]["label"] == "CH2 channel" and by["ch2"]["order"] == 20
    assert by["ch2"]["note"] == (  # rename leaves a note alone unless rename_notes says so
        "Mirror of ch1 (sheet /CH1/ -> /CH2/; geometry: mirror about the y axis). "
        "CH1 core per the design notes"
    )
    both = _by(_run(_spec({**mirror, "mirror": {**mirror["mirror"], "rename_notes": True}})).doc)
    assert both["ch2"]["note"].endswith("CH2 core per the design notes")
    assert both["ch2_amp"]["label"] == by["ch2_amp"]["label"] == "CH2 amp"
    assert by["ch2.logic"]["region"] is None  # a mirror sits elsewhere: regions are not copied
    assert {w["code"] for w in out.warnings} == {"mirror_region"}
    assert [by[c]["order"] for c in ("ch2_amp", "ch2.logic")] == [0, 10]  # the source's child order
    row = out.report["mirrors"][0]
    assert row == {
        "mirror": "ch2", "of": "ch1", "by": "sheet /CH1/ -> /CH2/",
        "pairs": [["R1", "R101"], ["U1", "U101"], ["C1", "C101"], ["U2", "U102"], ["C2", "C102"]],
        "skipped": [],
    }  # fmt: skip
    hand = {
        "id": "ch2", "label": "CH2 channel", "kind": "block", "domain": "analog", "order": 20,
        "note": by["ch2"]["note"], "members": [{"ref": "R101", "reason": "series R at the CH1 amp"}],
        "children": [
            {"id": "ch2_amp", "label": "CH2 amp", "seed": "U101", "members": ["U101", "C101"],
             "member_slack": {"C101": 2.0}},
            {"id": "ch2.logic", "members": ["U102", "C102"]},
        ],
    }  # fmt: skip
    written = _run(_spec(hand))
    assert model.dumps(written.doc) == model.dumps(out.doc)  # the mirror is exactly the hand-written copy
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(json.loads(model.dumps_json(out.doc)))


def test_by_sheet_is_the_default_and_several_instances_need_a_name() -> None:
    mirror = {"id": "ch2", "mirror": {"of": "ch1"}}
    out = _run(_spec(mirror), three=False)  # one other instance: no name needed
    assert out.report["mirrors"][0]["by"] == "sheet /CH1/ -> /CH2/"
    errs = _errors(_spec(mirror))
    assert errs == [
        {
            "path": "groups[1].mirror.sheet",
            "code": "invalid_plan",
            "message": "the source's sheets have several other instances (/CH2/, /CH3/): name one",
        }
    ]
    for name in ("CH3", "/CH3/", "/eeee"):
        out = _run(_spec({"id": "ch3", "mirror": {"of": "ch1", "sheet": name}}))
        assert sorted(m["ref"] for m in _by(out.doc)["ch3_amp"]["members"]) == ["C201", "U201"]
    errs = _errors(_spec({"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH9"}}))
    assert errs[0]["path"] == "groups[1].mirror.sheet" and "names no sheet instance" in errs[0]["message"]


def test_every_part_that_cannot_be_mapped_is_an_error_until_mapped_or_skipped() -> None:
    ch1 = {**CH1, "members": ["R1", "U50", "U60"]}  # U50 is on the root sheet, U60 on a one-instance sheet
    errs = _errors(_spec({"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2"}}, ch1=ch1))
    assert [(e["code"], e["message"]) for e in errs] == [
        ("mirror_unmapped", "U50 (the root sheet) has no counterpart in /CH2/: map it or skip it"),
        ("mirror_unmapped", "U60 (/CH1/) has no counterpart in /CH2/: map it or skip it"),
    ]  # (U60 shares /CH1/ but its symbol is in no other instance)
    fixed = {"of": "ch1", "sheet": "CH2", "skip": ["U50"], "map": {"U60": "U61"}}
    ok = _run(_spec({"id": "ch2", "mirror": fixed}, ch1=ch1))
    row = ok.report["mirrors"][0]
    assert row["skipped"] == ["U50"] and ["U60", "U61"] in row["pairs"]
    assert sorted(m["ref"] for m in _by(ok.doc)["ch2"]["members"]) == ["R101", "U61"]


def test_offset_and_map_with_value_warnings() -> None:
    ain1 = {"id": "ain1", "seed": "U60", "members": ["U60", "R60"]}
    errs = _errors({"groups": [ain1, {"id": "ain2", "mirror": {"of": "ain1", "offset": 2}}]})
    assert [(e["code"], e["message"]) for e in errs] == [
        ("mirror_unmapped", "U60+2: no such part; map it or skip it")
    ]
    out = _run(
        {"groups": [ain1, {"id": "ain2", "mirror": {"of": "ain1", "offset": 2, "map": {"U60": "U61"}}}]}
    )
    assert sorted(m["ref"] for m in _by(out.doc)["ain2"]["members"]) == ["R62", "U61"]
    assert _by(out.doc)["ain2"]["seed"]["ref"] == "U61"
    assert out.report["mirrors"][0]["by"] == "refs +2"
    by_map = {"of": "ain1", "by": "map", "map": {"U60": "U61", "R60": "R63"}}
    out = _run({"groups": [ain1, {"id": "ain2", "mirror": by_map}]})
    assert out.warnings == [{"code": "mirror_value", "count": 1, "detail": "ain2: R63 (4k7) for R60 (1k)"}]
    errs = _errors(
        {"groups": [ain1, {"id": "ain2", "mirror": {"of": "ain1", "by": "map", "map": {"U60": "U61"}}}]}
    )
    assert [(e["code"], e["message"]) for e in errs] == [
        ("mirror_unmapped", "R60 is not in map: add it, or skip it")
    ]


def test_a_bad_mirror_is_reported_with_every_other_problem() -> None:
    spec = _spec(
        {"id": "m1", "mirror": {"of": "nope"}},
        {"id": "m2", "mirror": {"of": "m1"}},  # a mirror of a mirror
        {"id": "m3", "mirror": "ch1"},
        {"id": "m4", "mirror": {"of": "ch1", "sheet": "CH2", "by": "diagonal", "colour": 1}},
        {"id": "m5", "mirror": {"of": "ch1", "offset": True}},
        {"id": "m6", "mirror": {"of": "ch1", "offset": 10**9}},
        {"id": "m7", "mirror": {"of": "ch1", "sheet": "CH2"}, "members": ["U1"], "seed": "U1"},
        {"id": "m8", "mirror": {"of": "ch1", "sheet": "CH2", "rename": {str(i): "x" for i in range(30)}}},
        {"id": "m9", "mirror": {"of": "ch1", "sheet": "CH2", "map": {"U1": "U101", "C1": "U101"}}},
        {"id": "m10", "mirror": {"of": "ch1", "sheet": "CH2", "map": {"U9": "U101"}, "skip": ["U201"]}},
    )
    got = {(e["path"], e["code"]) for e in _errors(spec)}
    assert {
        ("groups[1].mirror.of", "invalid_plan"),
        ("groups[2].mirror.of", "invalid_plan"),
        ("groups[3].mirror", "invalid_plan"),
        ("groups[4].mirror.colour", "invalid_plan"),
        ("groups[4].mirror.by", "invalid_plan"),
        ("groups[5].mirror.offset", "invalid_plan"),
        ("groups[6].mirror.offset", "invalid_plan"),
        ("groups[7].members", "invalid_plan"),
        ("groups[7].seed", "invalid_plan"),
        ("groups[8].mirror.rename", "invalid_plan"),
        ("groups[9].mirror", "invalid_plan"),  # U101 is the counterpart of two parts
        ("groups[10].mirror.map.U9", "unknown_component"),
        ("groups[10].mirror.skip[0]", "invalid_plan"),  # U201 is not in the source
    } <= got
    # a copied part claimed twice is the usual claim error, at the copy's path
    errs = _errors(
        _spec({"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2"}}, {"id": "x", "members": ["C101"]})
    )
    assert (
        errs[0]["path"] == "groups[2].members[0]"
        and "also at groups[1].mirror(ch1_amp)" in errs[0]["message"]
    )
    # a source that holds a mirror cannot be copied
    nested = {
        **CH1,
        "children": [*CH1["children"], {"id": "inner", "mirror": {"of": "ch1_amp", "sheet": "CH3"}}],
    }
    errs = _errors(_spec({"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2"}}, ch1=nested))
    assert any(e["path"] == "groups[1].mirror.of" and "is a mirror" in e["message"] for e in errs)


def test_mirrors_are_deterministic_and_yaml_or_object_alike() -> None:
    spec = _spec(
        {"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2"}}, {"id": "ch3", "mirror": {"of": "ch1"}}
    )
    spec["groups"][2]["mirror"]["sheet"] = "CH3"
    a, b = _run(spec), _run(yaml.safe_dump(spec, sort_keys=False))
    assert model.dumps(a.doc) == model.dumps(b.doc) and a.report == b.report and a.warnings == b.warnings
    assert spec["groups"][1] == {
        "id": "ch2",
        "mirror": {"of": "ch1", "sheet": "CH2"},
    }  # the input is untouched


def test_hostile_mirrors_stop_at_the_caps_quickly() -> None:
    big = {"id": "src", "members": [f"U{k}" for k in (1, 2, 101, 102, 201, 202)] * 400}  # 2400 names
    spec = {"groups": [big, *({"id": f"m{i}", "mirror": {"of": "src", "offset": 1}} for i in range(1500))]}
    t = time.monotonic()
    with pytest.raises(SpecError) as info:
        _run(spec)
    assert time.monotonic() - t < 10
    assert info.value.stopped and len(info.value.errors) <= MAX_ERRORS
    alias = "groups:\n  - {id: a, members: [U1]}\n  - {id: b, mirror: &m {of: a}}\n  - {id: c, mirror: *m}\n"
    with pytest.raises(SpecError) as info:
        _run(alias)
    assert info.value.errors[0]["code"] == "invalid_plan" and "not YAML" in info.value.errors[0]["message"]
    deep: dict[str, Any] = {"id": "g0", "members": ["U1"]}
    for i in range(1, 400):
        deep = {"id": f"g{i}", "children": [deep]}
    errs = _errors({"groups": [deep, {"id": "m", "mirror": {"of": "g399", "sheet": "CH2"}}]})
    assert any("nest at most" in e["message"] for e in errs)


def test_rename_is_one_pass_and_cannot_grow_text_past_the_caps() -> None:
    # one pass, longest text first: CH1 -> CH2 is not then turned into CH3
    m = {
        "id": "ch2",
        "mirror": {"of": "ch1", "sheet": "CH2", "rename": {"CH1": "CH2", "CH2": "CH3", "C": "K"}},
    }
    by = _by(_run(_spec(m)).doc)
    assert by["ch2_amp"]["label"] == "CH2 amp" and by["ch2"]["label"] == "CH2 channel"
    # each side of a pair is short, so text grows by a bounded factor; past a cap it is an error
    long = {"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2", "rename": {"a": "b" * 41}}}
    errs = _errors(_spec(long))
    assert any(e["path"] == "groups[1].mirror.rename" and "40 characters" in e["message"] for e in errs)
    note = {**CH1, "children": [{**CH1["children"][0], "note": "a" * 100}, CH1["children"][1]]}
    grow = {
        "id": "ch2",
        "mirror": {
            "of": "ch1",
            "sheet": "CH2",
            "rename": {"a": "b" * 40, "C": "x" * 40},
            "rename_notes": True,
        },
    }
    t = time.monotonic()
    errs = _errors(_spec(grow, ch1=note))
    assert time.monotonic() - t < 5
    msgs = [e["message"] for e in errs if e["path"] == "groups[1].mirror.rename"]
    assert any("note of ch2_amp grows to 4000 characters, over 1000" in x for x in msgs)
    assert any(x.startswith("label of ch2 grows to") for x in msgs)


def test_copied_ids_that_collide_name_both_sources() -> None:
    ch1 = {**CH1, "order": ["ch1.logic", "logic"]}
    ch1["children"] = [{**CH1["children"][0], "id": "ch1.logic"}, CH1["children"][1]]
    errs = _errors(_spec({"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2"}}, ch1=ch1))
    assert any(
        e["path"] == "groups[1].mirror" and "ch1.logic and logic both become ch2.logic" in e["message"]
        for e in errs
    )
    errs = _errors(_spec({"id": "ch1_amp", "mirror": {"of": "ch1", "sheet": "CH2"}}))
    assert any(
        "duplicate group id" in e["message"] and "in place of the source id" in e["message"] for e in errs
    )


def test_the_plan_check_expands_mirrors_of_a_spec_with_errors() -> None:
    from copperlint.intent.assembly import plancheck

    static, facts, intent = _board()
    spec = _spec({"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2"}}, {"id": "bad", "members": ["Q99"]})
    plan = plancheck.read_plan(static, facts, intent, DEFAULT, spec=spec, fill=False)
    assert plan.errors and "Q99" in json.dumps(plan.errors)
    refs = {
        g: sorted(static.footprints[r].ref for r in plan.groups[g].own)
        for g in ("ch2", "ch2_amp", "ch2.logic")
    }
    assert refs == {"ch2": ["R101"], "ch2_amp": ["C101", "U101"], "ch2.logic": ["C102", "U102"]}


def test_rename_notes_must_be_true_or_false() -> None:
    m = {
        "id": "ch2",
        "mirror": {"of": "ch1", "sheet": "CH2", "rename": {"CH1": "CH2"}, "rename_notes": "yes"},
    }
    errs = _errors(_spec(m))
    assert any(e["path"] == "groups[1].mirror.rename_notes" for e in errs)
