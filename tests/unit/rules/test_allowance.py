"""Allowances: an approved ``param: allow`` limit moves a HARD instance to the report's ``allowed`` list."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from hard_boards import MM, Part, build, rect
from jsonschema import Draft202012Validator

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import BoardStatic, Placement, Routing, RuleArea
from copperlint.rules.allowance import allowance_specs, resolve_allowances
from copperlint.rules.engine import lint, lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

ROOT = Path(__file__).resolve().parents[3]
CITE = [{"ref_text": "package note", "quote": "stacked parts are intended"}]


def ruleset(*ids: str) -> RuleSet:
    return RuleSet("1.0.0", tuple(REGISTRY.get(i) for i in sorted(ids)), load_catalog())


def allow(rule: str, on: dict[str, Any], basis: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": "A1",
        "rule": rule,
        "param": "allow",
        "value": True,
        "on": on,
        "allowance": {"basis": basis},
        "note": "a shield can sits over this part",
        "citations": CITE,
        "provenance": {"by": "human", "approved_by": "Jane Doe"},
        "status": "approved",
        **extra,
    }


def usable(rule: str, on: dict[str, Any], basis: str) -> dict[str, Any]:
    entry = allow(rule, on, basis)
    if rule == "HARD-KEEPOUT":
        entry["allowance"]["within"] = "KO"
    return entry


def body(board: tuple[BoardStatic, Placement, Routing], rule: str, *limits: Any) -> dict[str, Any]:
    static, placement, routing = board
    return lint_body(static, placement, routing, {"limits": list(limits)}, {}, ruleset(rule))


def overlapping() -> tuple[BoardStatic, Placement, Routing]:
    return build([Part("A", 2 * MM, 2 * MM, 0, 0), Part("B", 2 * MM, 2 * MM, MM, 0)])


def outside() -> tuple[BoardStatic, Placement, Routing]:
    return build([Part("A", 2 * MM, 2 * MM, 50 * MM, 0)])


def in_keepout() -> tuple[BoardStatic, Placement, Routing]:
    area = RuleArea("KO", ("F.Cu",), rect(-MM, -MM, MM, MM), ("footprints",), None)
    return build([Part("A", MM, MM, 0, 0)], areas=[area])


CASES = [
    ("HARD-OVERLAP", overlapping, {"pair": ["B", "A"]}, "mechanical"),
    ("HARD-OUTLINE", outside, {"part": "A"}, "mechanical"),
    ("HARD-KEEPOUT", in_keepout, {"part": "A"}, "datasheet"),
]


@pytest.mark.parametrize(("rule", "make", "on", "basis"), CASES)
def test_an_allowed_instance_leaves_the_hard_count(rule: str, make: Any, on: Any, basis: str) -> None:
    plain = body(make(), rule)
    (v,) = plain["violations"]
    assert "allowed" not in plain and "allowed" not in plain["summary"]
    got = body(make(), rule, usable(rule, on, basis))
    assert got["violations"] == [] and got["summary"]["hard"] == 0
    assert got["summary"]["hard_magnitude"] == 0 and got["summary"]["allowed"] == 1
    assert got["summary"]["by_rule"][rule]["count"] == 0
    (a,) = got["allowed"]
    assert (a["id"], a["rule"], a["basis"], a["entry"], a["cited"]) == (
        v["id"],
        rule,
        basis,
        "limits/A1",
        True,
    )
    assert got == body(make(), rule, usable(rule, on, basis))


def test_the_report_with_an_allowance_validates() -> None:
    static, placement, routing = overlapping()
    entry = allow("HARD-OVERLAP", {"pair": ["A", "B"]}, "mechanical")
    entry["allowance"]["consequence"] = {"process": "hand fit the can"}
    report = lint(static, placement, routing, {"limits": [entry]}, {}, ruleset("HARD-OVERLAP"))
    schema = json.loads((ROOT / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(report)
    assert report["body"]["allowed"][0]["consequence"] == {"process": "hand fit the can"}


@pytest.mark.parametrize(
    "change",
    [
        {"status": "proposed"},
        {"provenance": {"by": "human", "approved_by": "policy:auto"}},
        {"allowance": {"basis": "fab_process"}},  # HARD-OVERLAP takes no such basis
        {"note": "short"},
        {"on": {"part": "A"}},  # a pair only
    ],
)
def test_an_unusable_allowance_changes_nothing(change: dict[str, Any]) -> None:
    entry = {**allow("HARD-OVERLAP", {"pair": ["A", "B"]}, "mechanical"), **change}
    got = body(overlapping(), "HARD-OVERLAP", entry)
    assert got["summary"]["hard"] == 1 and "allowed" not in got


@pytest.mark.parametrize("rule", ["HARD-PAD-SHORT", "HARD-ANCHOR", "HARD-EDGE-TAB", "TIMING-LEN"])
def test_other_hard_rules_take_no_allowance(rule: str) -> None:
    specs = allowance_specs(load_catalog())
    assert rule not in specs
    static, _, _ = overlapping()
    got = resolve_allowances(static, {"limits": [allow(rule, {"part": "A"}, "mechanical")]}, specs)
    assert got.rows == () and [u.kind for u in got.issues] == ["override_invalid"]


def test_within_narrows_a_keepout_allowance() -> None:
    entry = allow("HARD-KEEPOUT", {"part": "A"}, "datasheet")
    entry["allowance"]["within"] = "OTHER"
    assert body(in_keepout(), "HARD-KEEPOUT", entry)["summary"]["hard"] == 1
    entry["allowance"]["within"] = "KO"
    assert body(in_keepout(), "HARD-KEEPOUT", entry)["summary"]["hard"] == 0


def test_a_keepout_allowance_needs_within() -> None:
    entry = allow("HARD-KEEPOUT", {"part": "A"}, "datasheet")
    got = body(in_keepout(), "HARD-KEEPOUT", entry)
    assert got["summary"]["hard"] == 1 and "allowed" not in got
    specs = allowance_specs(load_catalog())
    (issue,) = resolve_allowances(in_keepout()[0], {"limits": [entry]}, specs).issues
    assert issue.kind == "override_invalid" and "within" in issue.detail


@pytest.mark.parametrize(
    ("hint", "allowed"),
    [
        ("keepout area 'KO'", True),
        ("keepout area [KO]", True),
        ("keepout area 'KO 2'", False),
        ("keepout area 'RF KO'", False),
        ("KOMPONENT in a keepout area", False),
    ],
)
def test_a_drc_item_matches_the_whole_area_name(hint: str, allowed: bool) -> None:
    static = in_keepout()[0]
    specs = allowance_specs(load_catalog())
    entry = usable("HARD-KEEPOUT", {"part": "A"}, "datasheet")
    allowances = resolve_allowances(static, {"limits": [entry]}, specs)
    (vtype, *_) = specs["HARD-KEEPOUT"].drc
    row = {**drc_row(vtype, ["A"], [static.footprints[0].key]), "hint": hint}
    kept, passed = allowances.split_drc([row])
    assert (len(kept), len(passed)) == ((0, 1) if allowed else (1, 0))


def keepout_rows(hint: str) -> tuple[Any, list[dict[str, Any]]]:
    static = in_keepout()[0]
    (vtype, *_) = allowance_specs(load_catalog())["HARD-KEEPOUT"].drc
    row = drc_row(vtype, ["A"], [static.footprints[0].key])
    return static, [{**row, "hint": f"KiCad DRC ({vtype}): Items not allowed (keepout area) | {hint}"}]


@pytest.mark.parametrize(
    ("hint", "allowed"),
    [
        ("Keepout area [KO] on F.Cu", True),  # the area is named: the entry's area matches
        ("Keepout area [OTHER] on F.Cu", False),  # another area: stays HARD
        ("Footprint A", False),  # no area named: stays HARD for an entry narrowed by within
    ],
)
def test_a_keepout_item_matches_its_named_area_only(hint: str, allowed: bool) -> None:
    specs = allowance_specs(load_catalog())
    static, rows = keepout_rows(hint)
    entry = usable("HARD-KEEPOUT", {"part": "A"}, "datasheet")
    kept, passed = resolve_allowances(static, {"limits": [entry]}, specs).split_drc(rows)
    assert (len(kept), len(passed)) == ((0, 1) if allowed else (1, 0))


def test_a_keepout_entry_without_within_allows_nothing() -> None:
    specs = allowance_specs(load_catalog())
    static, rows = keepout_rows("Footprint A")
    entry = usable("HARD-KEEPOUT", {"part": "A"}, "datasheet")
    entry["allowance"].pop("within")
    allowances = resolve_allowances(static, {"limits": [entry]}, specs)
    assert allowances.rows == ()  # HARD-KEEPOUT takes no allowance without within, so the item stays
    kept, _ = allowances.split_drc(rows)
    assert len(kept) == 1


def drc_row(vtype: str, refs: list[str], ids: list[str]) -> dict[str, Any]:
    return {
        "id": f"DRC-{vtype}:0123456789ab",
        "rule": f"DRC-{vtype}",
        "tier": "HARD",
        "refs": refs,
        "ids": ids,
        "measured": 0.0,
        "limit": None,
        "unit": "none",
        "hint": "KiCad DRC",
        "fix": [],
        "magnitude_mm": 0.0,
    }


def test_the_drc_merge_drops_exactly_the_allowed_item() -> None:
    static, placement, routing = overlapping()
    ids = sorted(fp.key for fp in static.footprints)
    external = [
        drc_row("courtyards_overlap", ["A", "B"], ids),
        drc_row("pth_inside_courtyard", ["A", "B"], ids),
    ]
    off = ruleset()  # HARD-OVERLAP not running, so KiCad's courtyard item is the one that reports it
    intent = {"limits": [allow("HARD-OVERLAP", {"pair": ["A", "B"]}, "mechanical")]}
    got = lint_body(static, placement, routing, intent, {}, off, external=external)
    assert [v["rule"] for v in got["violations"]] == ["DRC-pth_inside_courtyard"]
    assert [(a["rule"], a["entry"]) for a in got["allowed"]] == [("DRC-courtyards_overlap", "limits/A1")]
    assert got["summary"]["hard"] == 1
