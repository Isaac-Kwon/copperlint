"""Connection order does not depend on the order the pins come in."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from copperlint.copper.values import PadRef
from copperlint.solver.route.tree import Group, Pin, natural_key, prim_order


@given(
    st.lists(st.tuples(st.integers(0, 6), st.integers(0, 6)), min_size=1, max_size=8),
    st.randoms(use_true_random=False),
)
def test_prim_order_is_invariant_under_permutation(points, random) -> None:  # type: ignore[no-untyped-def]
    groups = [
        Group((Pin(PadRef(i, 0), (f"u{i:03d}", natural_key("1"), 0), p),)) for i, p in enumerate(points)
    ]
    shuffled = list(groups)
    random.shuffle(shuffled)
    order = prim_order(groups)
    assert prim_order(shuffled) == order
    assert order[0].key == min(g.key for g in groups)
    assert sorted(g.key for g in order) == sorted(g.key for g in groups)


def test_pad_numbers_sort_naturally() -> None:
    assert sorted(["10", "2", "A10", "A2", "1"], key=natural_key) == ["1", "2", "10", "A2", "A10"]
