"""PROX-CRIT reads ``filters`` entries: filter and driver parts next to the pin they serve."""

from __future__ import annotations

import math
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from prox_support import MM, Board, build, ctx, pad, part, with_placement

from copperlint.rules.base import Move
from copperlint.rules.builtin.prox_crit import ProxCrit

RULE = ProxCrit()


def filt(kind: str = "adc_input_rc", components: tuple[str, ...] = ("C1",), **extra: Any) -> dict[str, Any]:
    e = {"id": "F1", "kind": kind, "components": list(components), "target": "U1.1", "status": "approved",
         "provenance": {"source": "test"}, **extra}  # fmt: skip
    return {"filters": [e]}


def board(dx: int) -> Board:
    u = part(1, "U1", [pad("1", "AIN"), pad("2", "GND")])
    c = part(2, "C1", [pad("1", "AIN"), pad("2", "GND")])
    r = part(3, "R1", [pad("1", "AIN"), pad("2", "SRC")])
    return build([(u, (0, 0, 0, 0)), (c, (dx, 0, 0, 0)), (r, (3 * MM, 3 * MM, 0, 0))])


def run(b: Board, intent: dict[str, Any], **params: Any) -> list[Any]:
    return RULE.violations(b.static, b.placement, b.routing, intent, ctx(RULE, params=params))


@pytest.mark.parametrize(("dx", "fires"), [(5 * MM - 1, False), (5 * MM, False), (5 * MM + 1, True)])
def test_filter_limit_is_strict_to_the_nanometre(dx: int, fires: bool) -> None:
    vs = [v for v in run(board(dx), filt()) if v.discriminator.startswith("filter/")]
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit, v.nets) == (dx, 5 * MM, "mm", ("AIN",))
        assert v.limit_ref is not None and v.limit_ref.layer == "default"


def test_entry_distance_is_an_instance_limit_with_its_source() -> None:
    b = board(3 * MM)
    assert run(b, filt()) == []
    (v,) = run(b, filt(max_distance_mm=2.0))
    assert (v.limit, v.limit_ref.layer, v.limit_ref.entry) == (2 * MM, "instance", "filters/F1")
    assert "C1" in RULE.hint(v) and "F1" in RULE.hint(v)


def test_a_driver_has_no_default_distance() -> None:
    c = ctx(RULE)
    b = board(30 * MM)
    assert RULE.violations(b.static, b.placement, b.routing, filt("adc_driver", ("R1",)), c) == []
    assert any(u.kind == "filters:limit_required" for u in c.unknowns)
    (v,) = run(board(30 * MM), filt("adc_driver", ("C1",), max_distance_mm=10.0))
    assert v.measured == 30 * MM


def test_psu_filters_are_not_proximity_terms() -> None:
    entry: dict[str, Any] = {
        "id": "P1",
        "kind": "psu_filter",
        "element": "R1",
        "raw_net": "A",
        "clean_net": "B",
    }
    entry.update({"status": "approved", "provenance": {"source": "test"}})
    intent = {"filters": [entry]}
    assert run(board(30 * MM), intent) == []


def test_missing_target_is_unknown() -> None:
    c = ctx(RULE)
    intent = filt()
    intent["filters"][0]["target"] = "U9.1"
    b = board(1 * MM)
    assert RULE.violations(b.static, b.placement, b.routing, intent, c) == []
    assert c.unknowns


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(
        st.tuples(st.integers(1, 2), st.integers(-9, 9), st.integers(-9, 9), st.integers(0, 1)),
        min_size=1,
        max_size=6,
    )
)
def test_full_evaluation_equals_sum_of_deltas(seq: list[Any]) -> None:
    b = board(8 * MM)
    intent = filt(components=("C1", "R1"))
    c = ctx(RULE)

    def total(board_: Board) -> float:
        vs = RULE.violations(board_.static, board_.placement, board_.routing, intent, c)
        return 9.0 * math.fsum(v.cost or 0 for v in vs)

    state = RULE.prepare(b.static, b.placement, b.routing, intent, c)
    before, acc, cur = total(b), 0.0, b
    for row, x, y, side in seq:
        move = Move((row,), (x * MM,), (y * MM,), (0,), (side,))
        acc += RULE.delta_cost(state, move).soft
        state = RULE.apply(state, move)
        pl = cur.placement
        xs, ys, rs, ss = (list(map(int, a)) for a in (pl.x, pl.y, pl.rot, pl.side))
        xs[row], ys[row], ss[row] = x * MM, y * MM, side
        cur = with_placement(cur, xs, ys, rs, ss)
    assert total(cur) - before == pytest.approx(acc, abs=1e-9)
