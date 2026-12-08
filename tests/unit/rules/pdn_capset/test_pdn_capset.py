from __future__ import annotations

from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.pdn_capset import PdnCapset
from copperlint.rules.registry import REGISTRY

RULE = PdnCapset()
KINDS = {"GND": "ground", "VDD": "power", "V3": "power"}
ROLES = {"U1": "ic", "C1": "passive", "C2": "passive", "C3": "passive", "C4": "passive"}


def board(caps: list[tuple[str, float, str]] | None = None):  # noqa: ANN201
    """``(value, x mm, net)`` per capacitor C1, C2, ...; the IC sits at the origin with VDD on pad 1."""
    caps = [("100n", 2.0, "VDD"), ("100n", 3.0, "VDD"), ("10u", 8.0, "VDD")] if caps is None else caps
    parts = [PartSpec("U1", [PadSpec("1", (0, 0), "VDD"), PadSpec("2", (1, 0), "GND")], at=(0, 0))]
    values: dict[str, str] = {}
    for k, (value, x, net) in enumerate(caps, start=1):
        parts.append(PartSpec(f"C{k}", [PadSpec("1", (0, 0), net), PadSpec("2", (1, 0), "GND")], at=(x, 0)))
        values[f"C{k}"] = value
    return finish(BoardSpec(parts=parts), values=values)


def intent(items: list[dict[str, Any]] | None = None, **kw: Any) -> dict[str, Any]:
    items = (
        items if items is not None else [{"value_f": 1e-7, "min_count": 2}, {"value_f": 1e-5, "min_count": 1}]
    )
    return {"decap_requirements": [entry(id="SET", ic="U1", rail="VDD", items=items, **kw)]}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES, KINDS), intent=it if it is not None else intent(), **kw)


def test_registered() -> None:
    assert REGISTRY.get("PDN-CAPSET").tier == "SOFT"


def test_matching_set_is_quiet() -> None:
    assert go(board())[0] == []


def test_short_of_a_value() -> None:
    vs, _ = go(board([("100n", 2.0, "VDD"), ("10u", 8.0, "VDD")]))
    (v,) = vs
    assert (v.measured, v.limit, v.extra["need"], v.extra["have"]) == (1, 2, 2, 1)
    assert v.cost == 0.5
    vs, _ = go(board([("100n", 2.0, "VDD"), ("100n", 2.0, "VDD")]))
    assert [v.extra["value_f"] for v in vs] == [1e-5]


def test_value_band_and_a_capacitor_counts_once() -> None:
    # 0.1 uF written as 0.1u and 90 nF (within 20 %) count; 47n does not
    assert go(board([("0.1u", 2.0, "VDD"), ("90n", 2.0, "VDD"), ("10u", 8, "VDD")]))[0] == []
    assert len(go(board([("0.1u", 2.0, "VDD"), ("47n", 2.0, "VDD"), ("10u", 8, "VDD")]))[0]) == 1
    # one 100 nF capacitor never serves two items that both accept it
    items = [{"value_f": 1e-7, "min_count": 1}, {"value_f": 1.05e-7, "min_count": 1}]
    assert len(go(board([("100n", 2.0, "VDD")]), intent(items))[0]) == 1
    assert go(board([("100n", 2.0, "VDD")]), intent(items, value_tolerance=0.0))[0] != []


def test_capacitors_of_other_rails_dnp_and_unparsed_do_not_count() -> None:
    assert len(go(board([("100n", 2.0, "V3"), ("100n", 2.0, "VDD"), ("10u", 8, "VDD")]))[0]) == 1
    vs, ctx = go(board([("DNP", 2.0, "VDD"), ("100n", 2.0, "VDD"), ("10u", 8, "VDD")]))
    assert len(vs) == 1 and ctx.unknowns


def test_distance_limit_to_the_nanometre() -> None:
    items = [{"value_f": 1e-7, "min_count": 2, "max_dist_mm": 3.0}, {"value_f": 1e-5, "min_count": 1}]
    assert go(board(), intent(items))[0] == []
    items[0]["max_dist_mm"] = 2.999999
    (v,) = go(board(), intent(items))[0]
    assert (v.measured, v.limit, v.extra["far"]) == (1, 2, 1)
    assert v.limit_ref is not None and v.limit_ref.layer == "instance"
    # the entry's distance applies to the items without their own
    vs, _ = go(board(), intent([{"value_f": 1e-7, "min_count": 2}], max_dist_mm=2.999999))
    assert len(vs) == 1
    assert nm(3) == 3_000_000


def test_bad_items_and_missing_parts_are_unknowns() -> None:
    vs, ctx = go(board(), intent([{"value_f": 1e-7}]))
    assert vs == [] and ctx.not_applicable_reason and ctx.unknowns
    it = {
        "decap_requirements": [entry(id="S", ic="U1", rail="NOPE", items=[{"value_f": 1e-7, "min_count": 1}])]
    }
    assert go(board(), it)[1].not_applicable_reason
    assert go(board(), {})[1].not_applicable_reason


MOVE = st.tuples(
    st.integers(0, 3),
    st.integers(0, 12),
    st.integers(0, 6),
    st.sampled_from([0, 90_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    b = board()
    static, pl, _ = b
    moves = [move_of(pl, r, x=x * 1_000_000, y=y * 1_000_000, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    items = [{"value_f": 1e-7, "min_count": 2, "max_dist_mm": 3.0}, {"value_f": 1e-5, "min_count": 1}]
    check_deltas(RULE, static, pl, moves, intent=intent(items), facts=facts_of(static, ROLES, KINDS))
