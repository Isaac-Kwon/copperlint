"""VIA-IN-PAD: pin-scoped allowances and pads that require via-in-pad."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from routed_support import BoardSpec, PadSpec, PartSpec, via

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.intent.lint import CheckContext, dumps_intent, loads_intent
from copperlint.rules.allowance import allowance_specs
from copperlint.rules.base import InstanceKey
from copperlint.rules.builtin.via_in_pad import allowed_via_in_pad
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog
from copperlint.tools.intent_cli import CliError, approve_file

FORBID = {"via_in_pad": {"policy": "forbidden"}}
FILLED = {"via_in_pad": {"policy": "filled_capped_only"}}
CITE = [{"ref_text": "package data sheet", "quote": "place a via in this pad"}]
RULES = RuleSet("1.0.0", (REGISTRY.get("VIA-IN-PAD"),), load_catalog())


def spec(**via_kw: object) -> BoardSpec:
    pads = [PadSpec("1", (0.0, 0.0), "N", size=(1.0, 1.0)), PadSpec("2", (3.0, 0.0), "N", size=(1.0, 1.0))]
    vias = [via(10, 10, **via_kw), via(13, 10, **via_kw)]  # type: ignore[arg-type]
    return BoardSpec(parts=[PartSpec("C1", pads, at=(10.0, 10.0))], vias=vias)


def entry(param: str, on: dict[str, str], **extra: Any) -> dict[str, Any]:
    return {
        "id": "V1",
        "rule": "VIA-IN-PAD",
        "param": param,
        "value": True,
        "on": on,
        "citations": CITE,
        "provenance": {"by": "human", "approved_by": "Jane Doe"},
        "status": "approved",
        **extra,
    }


def body(board: BoardSpec, fab: dict[str, Any], *limits: Any) -> dict[str, Any]:
    static, placement, routing = board.build()
    return lint_body(static, placement, routing, {"limits": list(limits)}, fab, RULES)


def allowance(on: dict[str, str]) -> dict[str, Any]:
    return entry("allow", on, allowance={"basis": "datasheet"})


def test_pin_scope_allows_one_pad_and_not_the_next() -> None:
    got = body(spec(), FORBID, allowance({"pin": "C1.1"}))
    assert [v["pins"] for v in got["violations"]] == [["C1.2"]]
    assert [a["key"] for a in got["allowed"]] == [InstanceKey("pin", "fp:u00000#1").text()]
    part = body(spec(), FORBID, allowance({"part": "C1"}))
    assert part["violations"] == [] and part["summary"]["allowed"] == 2


def test_a_required_pad_under_a_forbidding_profile_is_one_hard_finding() -> None:
    got = body(spec(), FORBID, entry("required", {"pin": "C1.1"}))
    by_pin = {v["pins"][0]: v for v in got["violations"]}
    assert set(by_pin) == {"C1.1", "C1.2"} and got["summary"]["hard"] == 2
    conflict = by_pin["C1.1"]
    assert conflict["magnitude_mm"] == 0 and conflict["fix"] == []
    for text in ("C1", "pad 1", "limits/V1", "package data sheet", "filled and capped"):
        assert text in conflict["hint"]
    assert [(a["basis"], a["entry"]) for a in got["allowed"]] == [("datasheet", "limits/V1")]


def test_filled_and_capped_vias_satisfy_the_requirement() -> None:
    need = entry("required", {"part": "C1"})
    unknown = body(spec(), FILLED, need)
    assert unknown["summary"]["hard"] == 2 and unknown["summary"]["allowed"] == 2
    done = body(spec(filling=True, capping=True), FILLED, need)
    assert done["violations"] == [] and "allowed" not in done


def test_an_uncited_or_policy_approved_requirement_does_nothing() -> None:
    plain = body(spec(), FORBID)
    for bad in ({"citations": []}, {"provenance": {"by": "human", "approved_by": "policy:auto"}}):
        got = body(spec(), FORBID, entry("required", {"pin": "C1.1"}, **bad))
        assert got["violations"] == plain["violations"] and "allowed" not in got


def test_limits_approved_by_the_approve_command_are_honoured(tmp_path: Path) -> None:
    static, placement, routing = spec().build()
    proposed = [
        {**entry("required", {"pin": "C1.1"}), "id": "R1", "status": "proposed"},
        {**allowance({"pin": "C1.2"}), "status": "proposed"},
    ]
    for e in proposed:
        e["provenance"] = {"by": "human"}
    path = tmp_path / "design_intent.yaml"
    doc = {"schema": "copperlint/intent@0", "project": {"name": "t"}, "limits": proposed}
    path.write_text(dumps_intent(doc), encoding="utf-8")
    catalog = load_catalog()
    ctx = CheckContext(
        static=static,
        rules=REGISTRY.rules(),
        catalog_ids=frozenset(e.id for e in catalog),
        manual_items=frozenset(e.id for e in catalog if e.tier == "MANUAL"),
        allowable={k: a.bases for k, a in allowance_specs(catalog).items()},
        allow_scopes={k: a.scopes for k, a in allowance_specs(catalog).items()},
    )

    def report() -> dict[str, Any]:
        intent = loads_intent(path.read_text(encoding="utf-8"))
        return lint_body(static, placement, routing, intent, FORBID, RULES)

    def honoured(got: dict[str, Any]) -> tuple[bool, list[str]]:
        cited = any("limits/R1" in v["hint"] for v in got["violations"])
        return cited, [a["entry"] for a in got.get("allowed", [])]

    assert honoured(report()) == (False, [])
    refs = ["limits/R1", "limits/V1"]
    with pytest.raises(CliError):
        approve_file(path, ctx, refs=refs, by="claude")
    assert honoured(report()) == (False, [])
    assert len(approve_file(path, ctx, refs=refs, by="Jane Doe")) == 2
    assert honoured(report()) == (True, ["limits/R1", "limits/V1"])
    approved = path.read_text(encoding="utf-8")
    for machine in ("claude", "policy:auto"):
        path.write_text(approved.replace("Jane Doe", machine), encoding="utf-8")
        assert honoured(report()) == (False, [])


def test_the_pads_a_router_may_use() -> None:
    static, _, _ = spec().build()
    pin1 = frozenset({InstanceKey("pin", "fp:u00000#1")})
    assert allowed_via_in_pad(static, {"limits": [allowance({"pin": "C1.1"})]}, FORBID) == pin1
    need = {"limits": [entry("required", {"pin": "C1.1"})]}
    assert allowed_via_in_pad(static, need, FILLED) == pin1
    assert allowed_via_in_pad(static, need, FORBID) == frozenset()
