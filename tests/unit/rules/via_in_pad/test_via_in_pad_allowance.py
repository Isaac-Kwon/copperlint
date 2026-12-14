"""VIA-IN-PAD: pin-scoped allowances and pads that require via-in-pad."""

from __future__ import annotations

from typing import Any

from routed_support import BoardSpec, PadSpec, PartSpec, via

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.rules.base import InstanceKey
from copperlint.rules.builtin.via_in_pad import allowed_via_in_pad
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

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
        "provenance": {"by": "human"},
        "status": "approved",
        "approved_by": "Jane Doe",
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
    for bad in ({"citations": []}, {"approved_by": "policy:auto"}):
        got = body(spec(), FORBID, entry("required", {"pin": "C1.1"}, **bad))
        assert got["violations"] == plain["violations"] and "allowed" not in got


def test_the_pads_a_router_may_use() -> None:
    static, _, _ = spec().build()
    pin1 = frozenset({InstanceKey("pin", "fp:u00000#1")})
    assert allowed_via_in_pad(static, {"limits": [allowance({"pin": "C1.1"})]}, FORBID) == pin1
    need = {"limits": [entry("required", {"pin": "C1.1"})]}
    assert allowed_via_in_pad(static, need, FILLED) == pin1
    assert allowed_via_in_pad(static, need, FORBID) == frozenset()
