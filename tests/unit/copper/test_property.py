"""Random axis-aligned routing against a lattice oracle, plus shortest-path properties."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st
from synth import BoardSpec, PadSpec, PartSpec, nm, trk

from copperlint.copper import CopperModel

GRID = 8

point = st.tuples(st.integers(0, GRID), st.integers(0, GRID))


@st.composite
def routed(draw: st.DrawFn) -> tuple[list[tuple[tuple[int, int], tuple[int, int]]], list[tuple[int, int]]]:
    n = draw(st.integers(1, 9))
    segs = []
    for _ in range(n):
        a = draw(point)
        horizontal = draw(st.booleans())
        length = draw(st.integers(1, GRID))
        b = (min(a[0] + length, GRID), a[1]) if horizontal else (a[0], min(a[1] + length, GRID))
        if a != b:
            segs.append((a, b))
    pads = draw(st.lists(point, min_size=2, max_size=6, unique=True))
    return segs, pads


def lattice(a: tuple[int, int], b: tuple[int, int]) -> set[tuple[int, int]]:
    return {(x, y) for x in range(a[0], b[0] + 1) for y in range(a[1], b[1] + 1)}


def oracle(segs: list, pads: list) -> list[set[int]]:
    """Groups of pad indices joined by copper; two pieces join when they share a lattice point (width and
    pad size are far below the 1 mm grid, so copper overlaps only there)."""
    parent = list(range(len(segs) + len(pads)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    cover = [lattice(a, b) for a, b in segs] + [{p} for p in pads]
    for i in range(len(cover)):
        for j in range(i + 1, len(cover)):
            if cover[i] & cover[j]:
                parent[find(i)] = find(j)
    groups: dict[int, set[int]] = {}
    for k in range(len(pads)):
        groups.setdefault(find(len(segs) + k), set()).add(k)
    return sorted(groups.values(), key=min)


def build(segs: list, pads: list, dx: int = 0, dy: int = 0) -> CopperModel:
    spec = BoardSpec(
        parts=[
            PartSpec(f"P{k}", [PadSpec("1", (0, 0), "N", size=(0.3, 0.3))], at=(p[0] + dx, p[1] + dy))
            for k, p in enumerate(pads)
        ],
        tracks=[trk(a[0] + dx, a[1] + dy, b[0] + dx, b[1] + dy, w=0.2) for a, b in segs],
    )
    return spec.model()


@given(routed())
@settings(max_examples=60, deadline=None)
def test_components_match_lattice_oracle_and_translation(case: tuple) -> None:  # type: ignore[type-arg]
    segs, pads = case
    m = build(segs, pads)
    g = m.net("N")
    names = {m.static.footprints[r.fp].ref: r for r in g.pads}
    got = sorted(sorted(int(m.static.footprints[r.fp].ref[1:]) for r in grp) for grp in g.pad_components())
    want = sorted(sorted(s) for s in oracle(segs, pads))
    assert got == want
    assert len(names) == len(pads)
    # translating everything by a vector that is not a multiple of the grid changes nothing
    m2 = build(segs, pads, dx=13, dy=-7)
    g2 = m2.net("N")
    assert [len(c) for c in g2.pad_components()] == [len(c) for c in g.pad_components()]
    assert g2.total_length() == g.total_length()


@given(routed())
@settings(max_examples=60, deadline=None)
def test_shortest_path_is_metric_like(case: tuple) -> None:  # type: ignore[type-arg]
    segs, pads = case
    m = build(segs, pads)
    g = m.net("N")
    refs = list(g.pads)
    for a in refs:
        for b in refs:
            p, q = g.shortest_path(a, b), g.shortest_path(b, a)
            assert (p is None) == (q is None) == (not g.connected(a, b))
            if p is not None and q is not None:
                assert p.length == q.length
                assert (a == b) == (p.length == 0)
                assert p.length >= nm(0) and sum(s.length for s in p.steps) == p.length
                for c in refs:
                    r1, r2 = g.shortest_path(a, c), g.shortest_path(c, b)
                    if r1 is not None and r2 is not None:
                        assert p.length <= r1.length + r2.length
