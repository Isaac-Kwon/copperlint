"""Per-instance limits on PROX-CRIT: crystal terms, load capacitors and intent pairs."""

from __future__ import annotations

from typing import Any

import pytest
from prox_support import MM, proximity_entry, run
from test_prox_crit import basic

from copperlint.rules.builtin.prox_crit import ProxCrit

RULE = ProxCrit()
PROV = {"by": "human"}


def limit(param: str, value: float, on: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "L1", "rule": "PROX-CRIT", "param": param, "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


CRYSTAL_ON = [
    ("pair", {"pair": ["Y1", "U1.1"]}),
    ("pin", {"pin": "U1.1"}),
    ("part", {"part": "Y1"}),
]


@pytest.mark.parametrize(("kind", "on"), CRYSTAL_ON)
def test_crystal_limit_loosens_and_tightens(kind: str, on: dict[str, Any]) -> None:
    b, f = basic(7 * MM)  # over the 6 mm test limit
    assert len(run(RULE, b, f)) == 1
    assert run(RULE, b, f, {"limits": [limit("max_distance_mm", 8.0, on)]}) == []
    b2, f2 = basic(5 * MM)
    assert run(RULE, b2, f2) == []
    (v,) = run(RULE, b2, f2, {"limits": [limit("max_distance_mm", 4.0, on)]})
    ref = v.limit_ref
    assert v.limit == 4 * MM and ref is not None and (ref.layer, ref.entry) == ("instance", "limits/L1")
    assert ref.key is not None and ref.key.kind == kind


@pytest.mark.parametrize(
    "on", [{"pair": ["C1", "Y1"]}, {"part": "C1"}, {"part": "Y1"}], ids=["pair", "cap", "xtal"]
)
def test_load_capacitor_limit(on: dict[str, Any]) -> None:
    b, f = basic(2 * MM, caps=((1_500_000, 0, 0),))
    assert run(RULE, b, f) == []
    (v,) = run(RULE, b, f, {"limits": [limit("load_cap_max_distance_mm", 1.0, on)]})
    assert v.limit == MM and v.discriminator.startswith("load/")
    assert v.limit_ref is not None and v.limit_ref.param == "load_cap_max_distance_mm"


def test_an_intent_pair_takes_its_limit_from_its_params_and_says_so() -> None:
    b, f = basic(7 * MM)
    entry = {
        **proximity_entry("PAIR1", "PROX-CRIT", "Y1", {"ref": "U1", "pin": "1"}, {"max_distance_mm": 9.0}),
        "provenance": PROV,
    }
    entry2 = {**entry, "params": {"max_distance_mm": 2.0}, "id": "PAIR2"}
    intent_terms = [
        v for v in run(RULE, b, f, {"proximity_rules": [entry2]}) if v.discriminator.startswith("intent/")
    ]
    (v,) = intent_terms
    ref = v.limit_ref
    assert (
        v.limit == 2 * MM
        and ref is not None
        and (ref.layer, ref.entry) == ("instance", "proximity_rules/PAIR2")
    )


def test_the_limit_of_an_unnamed_pair_follows_the_crystal_limit() -> None:
    b, f = basic(7 * MM)
    entry = {**proximity_entry("PAIR1", "PROX-CRIT", "Y1", {"ref": "U1", "pin": "1"}), "provenance": PROV}
    vs = [v for v in run(RULE, b, f, {"proximity_rules": [entry]}) if v.discriminator.startswith("intent/")]
    assert len(vs) == 1 and vs[0].limit == 6 * MM
