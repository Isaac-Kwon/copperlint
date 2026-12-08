"""What every constraint rule does with entries: not applicable, proposed, unresolved, stale; the report; the
catalogue; the committed boards."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from con_support import MM, Part, build, con, intent_of, of_kind, run, scene
from jsonschema import Draft202012Validator, FormatChecker

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Routing
from copperlint.intent.evidence import part_fingerprint
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import RuleContext
from copperlint.rules.engine import lint
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

ROOT = Path(__file__).resolve().parents[4]
IDS = ["CON-DIST", "CON-REGION", "CON-SIDE", "CON-ORIENT", "CON-SPREAD", "CON-NET-LEN", "CON-NET-VIAS"]
PLACEMENT = IDS[:6]


def test_the_seven_rules_are_catalogued_soft_p2_and_registered() -> None:
    catalog = {e.id: e for e in load_catalog()}
    for rid in IDS:
        row = catalog[rid]
        assert (row.tier, row.status, row.milestone) == ("SOFT", "implemented", "M2")
        rule = REGISTRY.get(rid)
        assert rule.tier == "SOFT" and rule.version == 1
        assert rule.default_priority is not None and rule.default_priority.value == "P2"
    assert {catalog[r].stage for r in IDS} == {"placement", "both", "routing"}
    assert catalog["CON-NET-LEN"].stage == "both" and catalog["CON-NET-VIAS"].stage == "routing"
    for rid in ("CON-NET-LEN", "CON-NET-VIAS"):
        assert getattr(REGISTRY.get(rid), "holds_routing", False)
    for rid in PLACEMENT[:5]:
        assert not getattr(REGISTRY.get(rid), "holds_routing", False)
    assert REGISTRY.get("CON-NET-VIAS").needs == frozenset({"tracks"})
    assert len({e.id for e in load_catalog()}) == len(load_catalog())


@pytest.mark.parametrize("kind", IDS)
def test_not_applicable_without_entries_and_proposed_entries_are_ignored(kind: str) -> None:
    static, pl, intent = scene()
    rule = REGISTRY.get(kind)
    vs, ctx = run(rule, static, pl, intent={})
    assert vs == [] and ctx.not_applicable_reason == f"the intent has no {kind} constraints"
    sub = of_kind(intent, kind) if kind in PLACEMENT else intent_of(con(kind, net="N", max_vias=0))
    for e in sub["constraints"]:
        e["status"] = "proposed"
    vs, ctx = run(rule, static, pl, intent=sub)
    assert vs == [] and ctx.not_applicable_reason is not None
    # entries of another kind do not count
    other = intent_of(con("CON-SIDE" if kind != "CON-SIDE" else "CON-DIST", a="P0", b="P1", max_mm=1))
    assert run(rule, static, pl, intent=other)[1].not_applicable_reason is not None


@pytest.mark.parametrize("kind", PLACEMENT)
def test_unresolved_tokens_are_unknowns_and_other_entries_still_judged(kind: str) -> None:
    static, pl, intent = scene()
    sub = of_kind(intent, kind)
    good, _ = run(REGISTRY.get(kind), static, pl, intent=sub)
    bad = intent_of(
        {
            **sub["constraints"][0],
            "id": "BROKEN",
            "a": "NOPE",
            "from": "NOPE.1",
            "components": ["NOPE"],
            "relative_to": "NOPE",
            "same_side_as": "NOPE",
            "net": "NOPE",
        },
        *sub["constraints"],
    )
    vs, ctx = run(REGISTRY.get(kind), static, pl, intent=bad)
    assert [v for v in vs if not v.discriminator.startswith("BROKEN")] == good
    assert not any(v.discriminator.startswith("BROKEN") for v in vs)
    assert ctx.unknowns and not ctx.not_applicable_reason


def test_a_stale_bound_entry_is_not_applied() -> None:
    static, pl, _ = build(
        [Part("A", [("1", 0, 0, "N")], at=(0, 0)), Part("B", [("1", 0, 0, "N")], at=(20 * MM, 0))]
    )
    a = static.footprints[0]
    entry = con("CON-DIST", a="A", b="B", max_mm=5, bound={"parts": {a.key: part_fingerprint(a)}})
    rule = REGISTRY.get("CON-DIST")
    vs, ctx = run(rule, static, pl, intent=intent_of(entry))
    assert len(vs) == 1 and not ctx.unknowns
    entry["bound"]["parts"][a.key] = "sha256:" + "0" * 64
    vs, ctx = run(rule, static, pl, intent=intent_of(entry))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["override_stale"]
    assert not ctx.not_applicable_reason


def test_a_cited_entry_says_so_in_limit_source() -> None:
    static, pl, _ = build([Part("A", [("1", 0, 0, "N")]), Part("B", [("1", 0, 0, "N")], at=(20 * MM, 0))])
    cited = con(
        "CON-DIST",
        a="A",
        b="B",
        max_mm=5,
        citations=[{"ref_text": "app note", "quote": "keep within five mm"}],
    )
    (v,) = run(REGISTRY.get("CON-DIST"), static, pl, intent=intent_of(cited))[0]
    assert v.limit_ref is not None and v.limit_ref.cited


def test_instance_counts() -> None:
    static, pl, intent = scene()
    for kind, expected in (("CON-REGION", (3 + 5 + 2, 2)), ("CON-ORIENT", (5, 3)), ("CON-SIDE", (4, 2))):
        rule = REGISTRY.get(kind)
        sub = of_kind(intent, kind)
        vs, ctx = run(rule, static, pl, intent=sub)
        c = RuleContext(kind, 1.0, {}, facts=ctx.facts)
        total, fired = rule.instance_counts(static, pl, Routing(), sub, c, vs)  # type: ignore[attr-defined]
        assert (total, fired) == expected


def test_the_report_names_the_entry_as_the_limit_source_and_validates() -> None:
    static, pl, intent = scene()
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    report = lint(static, pl, Routing(), intent, {}, ruleset, generated_at="2026-01-01T00:00:00Z")
    body = report["body"]
    rows = [v for v in body["violations"] if v["rule"].startswith("CON-")]
    assert {v["rule"] for v in rows} >= {
        "CON-DIST",
        "CON-REGION",
        "CON-SIDE",
        "CON-ORIENT",
        "CON-SPREAD",
        "CON-NET-LEN",
    }
    for v in rows:
        assert v["limit_source"]["layer"] == "instance" and v["limit_source"]["entry"].startswith(
            "constraints/"
        )
        assert v["limit_source"]["cited"] is False
        assert v["priority"] == "P2" and v["tier"] == "SOFT"
    assert body["ruleset"]["rules"]["CON-NET-VIAS"]["status"] == "not_applicable"
    schema = json.loads((ROOT / "schemas" / "report.schema.json").read_text("utf-8"))
    errors = [
        e.message for e in Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(report)
    ]
    assert not errors, errors
    again = lint(static, pl, Routing(), intent, {}, ruleset, generated_at="2026-01-01T00:00:00Z")
    assert json.dumps(again["body"], sort_keys=True) == json.dumps(body, sort_keys=True)


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_on_the_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    fps = res.static.footprints
    refs = [fp.ref for fp in fps[:4]]
    net = next((p.net for fp in fps for p in fp.pads if p.net), None)
    pin = next(f"{fp.ref}.{p.number}" for fp in fps for p in fp.pads if p.net == net)
    entries: list[dict[str, Any]] = [
        con("CON-DIST", "D", a=refs[0], b=refs[1], max_mm=3),
        con("CON-DIST", "D2", a=refs[0], b=refs[1], min_mm=30, measure="courtyard_gap"),
        con(
            "CON-REGION",
            "R",
            components=["*"],
            mode="keep_out",
            polygon_mm=[[0, 0], [30, 0], [30, 30], [0, 30]],
        ),
        con(
            "CON-REGION",
            "R2",
            components=refs,
            mode="keep_in",
            polygon_mm=[[0, 0], [30, 0], [30, 30], [0, 30]],
            basis="pads",
        ),
        con(
            "CON-REGION",
            "R3",
            components=["*"],
            mode="keep_out",
            frame="part",
            relative_to=refs[0],
            polygon_mm=[[-5, -5], [5, -5], [5, 5], [-5, 5]],
        ),
        con("CON-SIDE", "S", components=["*"], side="top"),
        con("CON-ORIENT", "O", components=["*"], allowed_rot_deg=[0, 180]),
        con("CON-SPREAD", "X", components=refs, max_extent_mm=5),
        con("CON-NET-LEN", "L", net=str(net), max_length_mm=5),
        con("CON-NET-VIAS", "V", net=str(net), max_vias=0),
    ]
    intent = intent_of(*entries)
    for kind in IDS:
        rule = REGISTRY.get(kind)
        first, _ = run(rule, res.static, res.placement, res.routing, intent=intent)
        again, _ = run(rule, res.static, res.placement, res.routing, intent=intent)
        assert first == again
    assert pin  # the net has pads
