"""Turning a net's unit moves into track segments, and tidying them.

Unit moves merge into straight segments that end at every junction, via and stub, so nothing connects to
the middle of a segment. Then 90 degree corners are chamfered and dangling ends removed. Neck-down at
narrow pads is already part of the access stubs.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass

from copperlint.solver.route.grid import Pt


@dataclass(frozen=True, slots=True, order=True)
class Seg:
    layer: int
    a: Pt
    b: Pt
    width: int


def _step(a: Pt, b: Pt) -> Pt:
    return ((b[0] > a[0]) - (b[0] < a[0]), (b[1] > a[1]) - (b[1] < a[1]))


def merge_edges(edges: Iterable[tuple[int, Pt, Pt]], anchors: Collection[Pt], width: int) -> list[Seg]:
    """Maximal straight runs of the ``(layer, a, b)`` unit moves, broken at ``anchors`` and junctions."""
    out: list[Seg] = []
    by_layer: dict[int, dict[Pt, set[Pt]]] = {}
    for layer, a, b in edges:
        if a != b:
            adj = by_layer.setdefault(layer, {})
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
    for layer, adj in sorted(by_layer.items()):

        def is_end(p: Pt, adj: dict[Pt, set[Pt]] = adj) -> bool:
            near = sorted(adj[p])
            if len(near) != 2 or p in anchors:
                return True
            return _step(near[0], p) != _step(p, near[1])

        used: set[tuple[Pt, Pt]] = set()
        for start in sorted(p for p in adj if is_end(p)):
            for first in sorted(adj[start]):
                if (start, first) in used:
                    continue
                prev, cur = start, first
                used |= {(prev, cur), (cur, prev)}
                while not is_end(cur):
                    nxt = next(q for q in adj[cur] if q != prev)
                    prev, cur = cur, nxt
                    used |= {(prev, cur), (cur, prev)}
                out.append(Seg(layer, start, cur, width))
    return out


def chamfer(segs: list[Seg], fixed: Collection[Pt], pitch: int, clear: Callable[[Seg], bool]) -> list[Seg]:
    """Replace each free 90 degree corner V by a diagonal from ``V - p*u_in`` to ``V + p*u_out``, when both
    legs are longer than one step and ``clear`` accepts the new piece."""
    segs = sorted(segs)
    added: list[Seg] = []
    corners: dict[tuple[int, Pt], list[int]] = {}
    for i, s in enumerate(segs):
        corners.setdefault((s.layer, s.a), []).append(i)
        corners.setdefault((s.layer, s.b), []).append(i)
    for (layer, v), pair in sorted(corners.items()):
        if len(pair) != 2 or v in fixed:
            continue
        ends: list[Pt] = []
        cuts: list[Pt] = []
        for i in pair:
            s = segs[i]
            far = s.b if s.a == v else s.a
            ux, uy = _step(v, far)
            dx, dy = abs(far[0] - v[0]), abs(far[1] - v[1])
            if (dx and dy and dx != dy) or max(dx, dy) <= pitch:
                break
            ends.append(far)
            cuts.append((v[0] + ux * pitch, v[1] + uy * pitch))
        if len(cuts) != 2 or segs[pair[0]].width != segs[pair[1]].width:
            continue
        u, w = _step(v, ends[0]), _step(v, ends[1])
        if u[0] * w[0] + u[1] * w[1] != 0:
            continue
        piece = Seg(layer, cuts[0], cuts[1], segs[pair[0]].width)
        if not clear(piece):
            continue
        for i, end, cut in zip(pair, ends, cuts, strict=True):
            segs[i] = Seg(layer, end, cut, segs[i].width)
        added.append(piece)
    return sorted(segs + added)


def drop_dangling(segs: list[Seg], anchored: Collection[Pt]) -> list[Seg]:
    """Remove segments with an end that touches no pad or via (``anchored``) and no other segment."""
    segs = sorted(set(segs))
    while True:
        count: dict[tuple[int, Pt], int] = {}
        for s in segs:
            count[(s.layer, s.a)] = count.get((s.layer, s.a), 0) + 1
            count[(s.layer, s.b)] = count.get((s.layer, s.b), 0) + 1
        kept = [s for s in segs if all(p in anchored or count[(s.layer, p)] > 1 for p in (s.a, s.b))]
        if len(kept) == len(segs):
            return segs
        segs = kept
