"""Per-instance loop limits on PROX-DECAP-TOPO, and the source the report names."""

from __future__ import annotations

from typing import Any

import pytest
from limits_support import source
from m2_support import MM, run
from test_prox_decap_topo import RULE, board

PROV = {"by": "human"}


def limit(param: str, value: float, on: dict[str, Any], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "PROX-DECAP-TOPO", "param": param, "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def loops(vs: list[Any]) -> list[Any]:
    return [v for v in vs if v.discriminator.endswith("|loop")]


ON = [{"pair": ["C1", "U1.1"]}, {"pin": "U1.1"}, {"part": "C1"}, {"net": "V33"}]


@pytest.mark.parametrize("on", ON, ids=["pair", "pin", "part", "net"])
def test_a_tighter_and_a_looser_loop_limit_change_the_verdict(on: dict[str, Any]) -> None:
    spec, facts = board(2.0, via_at="cap")
    assert loops(run(RULE, spec.build(), facts)[0]) == []
    (v,) = loops(run(RULE, spec.build(), facts, {"limits": [limit("max_loop_mm", 4.0, on)]})[0])
    assert v.limit == 4 * MM
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_loop_mm")
    assert (
        loops(
            run(
                RULE, spec.build(), facts, {"limits": [limit("max_loop_mm", 40.0, on)]}, {"max_loop_mm": 4.0}
            )[0]
        )
        == []
    )


def test_the_strictest_value_wins_and_the_entry_is_named() -> None:
    spec, facts = board(2.0, via_at="cap")
    two = [limit("max_loop_mm", 9.0, {"part": "C1"}), limit("max_loop_mm", 4.0, {"net": "V33"}, "L2")]
    (v,) = loops(run(RULE, spec.build(), facts, {"limits": two})[0])
    assert v.limit == 4 * MM and v.limit_ref is not None and v.limit_ref.entry == "limits/L2"
    assert v.limit_ref.key is not None and v.limit_ref.key.kind == "net"
    assert loops(run(RULE, spec.build(), facts, {"limits": two[:1]})[0]) == []


def test_the_default_limit_is_reported_as_the_default() -> None:
    spec, facts = board(2.0, via_at="cap")
    vs, _ = run(RULE, spec.build(), facts, None, {"max_loop_mm": 4.0})
    src = source(loops(vs)[0])
    assert src["layer"] == "ruleset" and src["param"] == "max_loop_mm"


def test_the_order_tolerance_is_reported() -> None:
    spec, facts = board(2.0, via_at="pin")
    vs = [v for v in run(RULE, spec.build(), facts)[0] if v.discriminator.endswith("|order")]
    assert vs and vs[0].limit_ref is not None and vs[0].limit_ref.param == "order_tol_mm"
