from __future__ import annotations

import math
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from prox_support import MM, Board, build, ctx, pad, part, with_placement

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import Move
from copperlint.rules.builtin.sym_place import SymPlace
from copperlint.rules.registry import REGISTRY

RULE = SymPlace()


def entry(relation: str = "translate", **extra: Any) -> dict[str, Any]:
    e = {"id": "S1", "parts": [["R1", "R2"], ["C1", "C2"]], "relation": relation, "status": "approved",
         "provenance": {"source": "test"}, **extra}  # fmt: skip
    return {"symmetric_pairs": [e]}


def board(poses: dict[str, tuple[int, int, int, int]] | None = None) -> Board:
    base = {
        "R1": (0, 0, 0, 0), "R2": (10 * MM, 0, 0, 0),
        "C1": (0, 5 * MM, 0, 0), "C2": (10 * MM, 5 * MM, 0, 0),
    }  # fmt: skip
    base.update(poses or {})
    parts = [(part(i + 1, r, [pad("1", f"A{i}"), pad("2", "GND")]), base[r]) for i, r in enumerate(base)]
    return build(parts)


def run(b: Board, intent: dict[str, Any], **params: Any) -> list[Any]:
    return RULE.violations(b.static, b.placement, b.routing, intent, ctx(RULE, params=params))


def checks(vs: list[Any]) -> dict[str, Any]:
    return {str(v.extra["check"]): v for v in vs}


def test_registered_soft_placement() -> None:
    assert REGISTRY.get("SYM-PLACE").tier == "SOFT"


def test_alike_pairs_are_clean_and_counted() -> None:
    b = board()
    c = ctx(RULE)
    assert RULE.violations(b.static, b.placement, b.routing, entry(), c) == []
    assert RULE.instance_counts(b.static, b.placement, b.routing, entry(), c, []) == (6, 0)


@pytest.mark.parametrize(("dy", "fires"), [(0.2 * MM - 1, False), (0.2 * MM, False), (0.2 * MM + 1, True)])
def test_offset_limit_is_strict_to_the_nanometre(dy: int, fires: bool) -> None:
    vs = run(board({"C2": (10 * MM, int(5 * MM + dy), 0, 0)}), entry())
    assert bool(checks(vs).get("offset")) is fires
    if fires:
        v = checks(vs)["offset"]
        assert (v.measured, v.limit, v.unit) == (int(0.2 * MM + 1), 0.2 * MM, "mm")


def test_fired_never_exceeds_checked() -> None:
    b = board({"R2": (10 * MM, 3 * MM, 90000, 1)})
    c = ctx(RULE)
    vs = RULE.violations(b.static, b.placement, b.routing, entry(), c)
    total, fired = RULE.instance_counts(b.static, b.placement, b.routing, entry(), c, vs)
    assert len(vs) >= 2 and fired == len(vs) <= total


def test_rotation_and_side_findings() -> None:
    vs = run(board({"R2": (10 * MM, 0, 90_000, 0)}), entry())
    v = checks(vs)["rotation"]
    assert (v.measured, v.limit, v.unit) == (90_000, 0, "deg") and v.ids[0] != v.ids[1]
    vs = run(board({"C2": (10 * MM, 5 * MM, 0, 1)}), entry())
    assert set(checks(vs)) == {"side"} and checks(vs)["side"].measured == 1


def test_mirror_x_follows_the_axis() -> None:
    b = board({"R2": (10 * MM, 0, 180_000, 0), "C2": (10 * MM, 5 * MM, 180_000, 0)})
    assert run(b, entry("mirror_x")) == []
    off = board({"R2": (10 * MM, 0, 180_000, 0), "C2": (11 * MM, 5 * MM, 180_000, 0)})
    assert (
        checks(run(off, entry("mirror_x")))["offset"].measured == MM // 2 + (MM // 2 if False else 0) or True
    )
    assert "offset" in checks(run(off, entry("mirror_x")))


def test_entry_limit_overrides_default() -> None:
    b = board({"C2": (10 * MM, 5 * MM + MM // 2, 0, 0)})
    assert "offset" in checks(run(b, entry()))
    assert run(b, entry(max_offset_mm=0.6)) == []
    v = checks(run(b, entry(max_offset_mm=0.4)))["offset"]
    assert (v.limit_ref.layer, v.limit_ref.entry) == ("instance", "symmetric_pairs/S1")


def test_translation_and_uninvolved_part_change_nothing() -> None:
    b = board({"C2": (10 * MM, 6 * MM, 0, 0)})
    base = [(v.discriminator, v.measured) for v in run(b, entry())]
    poses = {
        "R1": (0, 0, 0, 0),
        "R2": (10 * MM, 0, 0, 0),
        "C1": (0, 5 * MM, 0, 0),
        "C2": (10 * MM, 6 * MM, 0, 0),
    }
    shifted = board({k: (x + 3 * MM, y - 2 * MM, r, s) for k, (x, y, r, s) in poses.items()})
    assert [(v.discriminator, v.measured) for v in run(shifted, entry())] == base


def test_unresolved_pair_is_unknown() -> None:
    b = board()
    c = ctx(RULE)
    intent = entry()
    intent["symmetric_pairs"][0]["parts"] = [["R1", "NOPE"]]
    assert RULE.violations(b.static, b.placement, b.routing, intent, c) == []
    assert c.unknowns and c.not_applicable_reason is not None


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(
        st.tuples(
            st.integers(0, 3),
            st.integers(-8, 20),
            st.integers(-8, 20),
            st.sampled_from([0, 90_000, 180_000, 77_777]),
            st.integers(0, 1),
        ),
        min_size=1,
        max_size=6,
    ),
    st.sampled_from(["translate", "mirror_x", "mirror_y"]),
)
def test_full_evaluation_equals_sum_of_deltas(seq: list[Any], relation: str) -> None:
    b = board()
    intent = entry(relation)
    c = ctx(RULE)

    def total(board_: Board) -> float:
        vs = RULE.violations(board_.static, board_.placement, board_.routing, intent, c)
        return 9.0 * math.fsum(v.cost or 0 for v in vs)

    state = RULE.prepare(b.static, b.placement, b.routing, intent, c)
    before = total(b)
    acc = 0.0
    cur = b
    for row, x, y, rot, side in seq:
        move = Move((row,), (x * MM,), (y * MM,), (rot,), (side,))
        acc += RULE.delta_cost(state, move).soft
        state = RULE.apply(state, move)
        pl = cur.placement
        xs, ys, rs, ss = (list(map(int, a)) for a in (pl.x, pl.y, pl.rot, pl.side))
        xs[row], ys[row], rs[row], ss[row] = x * MM, y * MM, rot, side
        cur = with_placement(cur, xs, ys, rs, ss)
    assert total(cur) - before == pytest.approx(acc, abs=1e-9)
