"""Per-instance limits on PROX-DECAP: every key kind, the side variants, and identity-based keys."""

from __future__ import annotations

from typing import Any

import pytest
from prox_support import MM, build, ctx, decap, facts, pad, part, proximity_entry, run

from copperlint.rules.builtin.prox_decap import ProxDecap

RULE = ProxDecap()
S = "+3V3"
PROV = {"by": "human"}


def board(dx: int, *, cap_side: int = 0, refs: tuple[str, str] = ("U1", "C1")) -> tuple[Any, dict[str, Any]]:
    ic = part(1, refs[0], [pad("1", S, pintype="power_in"), pad("2", "SIG")])
    cap = part(2, refs[1], [pad("1", S), pad("2", "GND")])
    b = build([(ic, (0, 0, 0, 0)), (cap, (dx, 0, 0, cap_side))])
    return b, facts(decaps=[decap(b, refs[1], S, [(refs[0], "1")])])


def limit(
    on: dict[str, Any], value: float, param: str = "max_distance_mm", id_: str = "L1"
) -> dict[str, Any]:
    return {
        "id": id_, "rule": "PROX-DECAP", "param": param, "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def intent(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"limits": list(entries)}


ON = [
    ("pair", {"pair": ["C1", "U1.1"]}),
    ("pair", {"pair": ["C1", "U1"]}),
    ("pin", {"pin": "U1.1"}),
    ("part", {"part": "C1"}),
    ("part", {"part": "U1"}),
    ("net", {"net": S}),
]


@pytest.mark.parametrize(("kind", "on"), ON)
def test_an_instance_value_loosens_a_default_violation(kind: str, on: dict[str, Any]) -> None:
    b, f = board(5 * MM)
    assert run(RULE, b, f)[0].limit == 3_500_000
    assert run(RULE, b, f, intent(limit(on, 6.0))) == []
    assert kind


@pytest.mark.parametrize(("kind", "on"), ON)
def test_an_instance_value_tightens_and_the_violation_names_it(kind: str, on: dict[str, Any]) -> None:
    b, f = board(3 * MM)
    assert run(RULE, b, f) == []
    (v,) = run(RULE, b, f, intent(limit(on, 2.0)))
    assert v.limit == 2 * MM
    ref = v.limit_ref
    assert ref is not None and (ref.layer, ref.entry, ref.param) == (
        "instance",
        "limits/L1",
        "max_distance_mm",
    )
    assert ref.key is not None and ref.key.kind == kind and ref.key in ref.keys


def test_the_default_layers_are_reported_for_a_limit_nobody_overrode() -> None:
    b, f = board(11 * MM // 2)
    (v,) = run(RULE, b, f)
    assert v.limit_ref is not None and v.limit_ref.layer == "ruleset"  # the test context passes 3.5 mm
    c = ctx(RULE, f, tuned=True)
    (w,) = RULE.violations(b.static, b.placement, b.routing, {}, c)
    assert w.limit_ref is not None and w.limit_ref.layer == "default"


def test_an_explicit_statement_beats_the_side_split() -> None:
    b, f = board(3 * MM, cap_side=1)  # bottom cap, about 3.4 mm through the board
    c = ctx(RULE, f, tuned=True)
    (v,) = RULE.violations(b.static, b.placement, b.routing, {}, c)
    assert v.limit == 3 * MM and v.side == "both"
    assert v.limit_ref is not None and v.limit_ref.param == "max_distance_through_mm"
    loose = intent(limit({"pin": "U1.1"}, 4.0))
    assert RULE.violations(b.static, b.placement, b.routing, loose, ctx(RULE, f, tuned=True)) == []
    tight = intent(limit({"pin": "U1.1"}, 1.0))
    (w,) = RULE.violations(b.static, b.placement, b.routing, tight, ctx(RULE, f, tuned=True))
    assert w.limit == MM and w.limit_ref is not None and w.limit_ref.layer == "instance"
    both = intent(limit({"pin": "U1.1"}, 4.0), limit({"pin": "U1.1"}, 1.0, "max_distance_through_mm", "L2"))
    (x,) = RULE.violations(b.static, b.placement, b.routing, both, ctx(RULE, f, tuned=True))
    assert x.limit == MM and x.limit_ref is not None and x.limit_ref.entry == "limits/L2"


def test_the_proximity_rule_params_still_decide_and_are_reported() -> None:
    b, f = board(3 * MM)
    entry = proximity_entry("DECAP1", "PROX-DECAP", "C1", {"ref": "U1", "pin": "1"}, {"max_distance_mm": 2.0})
    (v,) = run(RULE, b, f, {"proximity_rules": [{**entry, "provenance": PROV}]})
    assert v.limit == 2 * MM
    ref = v.limit_ref
    assert ref is not None and (ref.layer, ref.entry) == ("instance", "proximity_rules/DECAP1")


def test_keys_follow_identity_not_the_reference_designator() -> None:
    ids = {"pin": "/5d1e7c2a-0000-4000-8000-000000000001.1"}
    results = []
    for refs in (("U1", "C1"), ("U7", "C9")):
        b, f = board(3 * MM, refs=refs)
        (v,) = run(RULE, b, f, intent(limit(ids, 2.0)))
        assert v.limit_ref is not None
        results.append((v.measured, v.limit, v.limit_ref.entry, v.limit_ref.key, v.ids))
    assert results[0] == results[1]
