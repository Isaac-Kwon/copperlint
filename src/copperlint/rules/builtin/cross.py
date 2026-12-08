"""CROSS: crossings between the ratsnests of non-plane nets (single-layer proxy).

Each net is reduced to its minimum spanning tree over pad centres (exact integer squared distances, fixed
tie order). The lint reports one aggregate violation for the whole board, like HPWL: ``measured`` is the
number of crossing edge pairs, the cost that count divided by the number of routable nets. A ratsnest on
one layer is no defect on a board routed on several, so no net pair is reported on its own; the worst pairs
(and the moves that would untangle them) are in the violation's ``extra`` for the placer and the viewer.

``delta_cost`` is always exact, so the sum of deltas equals the full evaluation. The expensive-rule
schedule (the ``every_n`` parameter, ``every_n_of(state)``) is a hint for the caller: it may call ``apply``
for every move but ask for the cost only every ``every_n`` moves and at the end, using ``total_cost`` (a
cached full evaluation of a state).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from copperlint.core.geometry import segments_cross
from copperlint.core.model import BoardStatic, Placement, Point, Routing
from copperlint.core.units import div_round, mdeg_to_deg
from copperlint.rules.base import (
    Delta,
    FixAction,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin._soft_common import Pose, fact_components, pad_centres, poses, routable_nets
from copperlint.rules.registry import REGISTRY

PRIM_ABOVE = 64
VEC_FROM = 12
"""Nets with at least this many pads take the vectorised Kruskal (below it the Python one is quicker)."""
VEC_UP_TO = 400
"""Above this many pads the pair table is too large; Prim takes over."""
MAX_FIX_CANDIDATES = 8
TOP_PAIRS = 10

PARAMS: Mapping[str, Param] = {
    "every_n": Param(50, "none", "provisional default; moves between cost queries when the rule is costly"),
}

# an edge: (px, py, qx, qy, row_p, row_q)
Edge = tuple[int, int, int, int, int, int]


def mst_pairs(points: Sequence[Point]) -> list[tuple[int, int]]:
    """MST edges ``(i, j)``, ``i < j``, in the order of ``(squared length, i, j)``.

    With that strict total order on edges the tree is unique, so Kruskal (small nets) and Prim (large
    nets) return the same tree.
    """
    n = len(points)
    if n < 2:
        return []

    def w(i: int, j: int) -> int:
        dx, dy = points[i][0] - points[j][0], points[i][1] - points[j][1]
        return dx * dx + dy * dy

    if VEC_FROM <= n <= VEC_UP_TO:
        found = _mst_vector(points)
        if found is not None:
            return found
    if n <= PRIM_ABOVE:
        edges = sorted((w(i, j), i, j) for i in range(n) for j in range(i + 1, n))
        parent = list(range(n))

        def find(a: int) -> int:
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        out: list[tuple[int, int]] = []
        for _, i, j in edges:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[ri] = rj
                out.append((i, j))
                if len(out) == n - 1:
                    break
        return out
    in_tree = [False] * n
    in_tree[0] = True
    best: list[tuple[int, int, int]] = [(w(0, j), 0, j) for j in range(n)]
    chosen: list[tuple[int, int, int]] = []
    for _ in range(n - 1):
        j = min((j for j in range(n) if not in_tree[j]), key=lambda k: best[k])
        chosen.append(best[j])
        in_tree[j] = True
        for k in range(n):
            if not in_tree[k]:
                cand = (w(j, k), min(j, k), max(j, k))
                if cand < best[k]:
                    best[k] = cand
    chosen.sort()
    return [(i, j) for _, i, j in chosen]


def _mst_vector(points: Sequence[Point]) -> list[tuple[int, int]] | None:
    """Kruskal over the numpy pair table, same strict order ``(squared length, i, j)``; None when the
    coordinates are too large for exact int64 squares."""
    pts = np.array(points, dtype=np.int64)
    if int(np.abs(pts).max()) >= VEC_LIMIT:
        return None
    n = len(points)
    ii, jj = np.triu_indices(n, 1)
    dx, dy = pts[ii, 0] - pts[jj, 0], pts[ii, 1] - pts[jj, 1]
    w = dx * dx + dy * dy
    order = np.lexsort((jj, ii, w))  # last key is the primary one; ``triu_indices`` is already (i, j) sorted  # pyright: ignore[reportUnknownMemberType]
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    out: list[tuple[int, int]] = []
    for i, j in zip(ii[order].tolist(), jj[order].tolist(), strict=True):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj
            out.append((i, j))
            if len(out) == n - 1:
                break
    return out


def net_edges(rows_pads: Sequence[tuple[int, int]], centres: Sequence[Sequence[Point]]) -> tuple[Edge, ...]:
    pts = [centres[r][p] for r, p in rows_pads]
    out: list[Edge] = []
    for i, j in mst_pairs(pts):
        a, b = pts[i], pts[j]
        if a == b:
            continue  # coincident pads: a zero-length edge never crosses
        out.append((a[0], a[1], b[0], b[1], rows_pads[i][0], rows_pads[j][0]))
    return tuple(out)


def _coords(edges: Sequence[Edge]) -> NDArray[np.int64]:
    return np.array([e[:4] for e in edges], dtype=np.int64).reshape(-1, 4)


def _boxes_of(arr: NDArray[np.int64]) -> NDArray[np.int64]:
    lo: NDArray[np.int64] = np.minimum(arr[:, :2], arr[:, 2:])
    hi: NDArray[np.int64] = np.maximum(arr[:, :2], arr[:, 2:])
    return np.concatenate((lo, hi), axis=1)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]


def _crosses(e: Edge, f: Edge) -> bool:
    return segments_cross((e[0], e[1]), (e[2], e[3]), (f[0], f[1]), (f[2], f[3]))


FEW = 24
"""Candidate pairs up to this number are tested in Python: cheaper than the numpy call overhead."""
VEC_LIMIT = 1 << 30
"""Coordinates below this magnitude keep every cross product inside int64, so the vectorised exact test is
exact; edges outside it take the Python test."""


def _cross_flags(p: NDArray[np.int64], q: NDArray[np.int64]) -> NDArray[np.bool_]:
    """Row-wise proper crossing of segment rows ``p`` and ``q`` (columns ax, ay, bx, by); exact."""
    if p.shape[0] == 0:
        return np.zeros(0, dtype=np.bool_)
    if int(np.abs(p).max()) >= VEC_LIMIT or int(np.abs(q).max()) >= VEC_LIMIT:
        return np.fromiter(
            (
                segments_cross((a[0], a[1]), (a[2], a[3]), (b[0], b[1]), (b[2], b[3]))
                for a, b in zip(p.tolist(), q.tolist(), strict=True)
            ),
            dtype=np.bool_,
            count=p.shape[0],
        )
    ax, ay, bx, by = p[:, 0], p[:, 1], p[:, 2], p[:, 3]
    cx, cy, dx, dy = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    rx, ry = bx - ax, by - ay
    sx, sy = dx - cx, dy - cy
    # signs of the four orientations; a proper crossing needs opposite non-zero signs on both segments
    o1 = np.sign(rx * (cy - ay) - ry * (cx - ax))
    o2 = np.sign(rx * (dy - ay) - ry * (dx - ax))
    o3 = np.sign(sx * (ay - cy) - sy * (ax - cx))
    o4 = np.sign(sx * (by - cy) - sy * (bx - cx))
    return (o1 * o2 < 0) & (o3 * o4 < 0)  # pyright: ignore[reportReturnType]


@dataclass(frozen=True, slots=True)
class EdgeStore:
    """All edges as flat arrays; ``net`` is the owning net index, ``xy`` the end points, ``box`` the bounds.

    The edges of one net are contiguous: net ``n`` owns ``edges[start[n]:start[n + 1]]``.
    """

    edges: tuple[Edge, ...]
    net: NDArray[np.int64]
    xy: NDArray[np.int64]
    box: NDArray[np.int64]
    start: tuple[int, ...]

    @staticmethod
    def build(per_net: Sequence[tuple[Edge, ...]]) -> EdgeStore:
        flat = [e for es in per_net for e in es]
        net = np.array([ni for ni, es in enumerate(per_net) for _ in es], dtype=np.int64)
        xy = _coords(flat)
        start = [0]
        for es in per_net:
            start.append(start[-1] + len(es))
        return EdgeStore(tuple(flat), net, xy, _boxes_of(xy), tuple(start))


def _box_hits(box: NDArray[np.int64], other: NDArray[np.int64]) -> NDArray[np.bool_]:
    """``hit[i, j]``: box ``i`` of ``box`` and box ``j`` of ``other`` overlap (closed)."""
    return (
        (box[:, None, 0] <= other[None, :, 2])
        & (box[:, None, 2] >= other[None, :, 0])
        & (box[:, None, 1] <= other[None, :, 3])
        & (box[:, None, 3] >= other[None, :, 1])
    )


def _count_against(store: EdgeStore, edges: Sequence[Edge], skip: set[int]) -> int:
    """Crossings between ``edges`` and the stored edges whose net is not in ``skip``."""
    if not store.edges or not edges:
        return 0
    xy = _coords(edges)
    box = _boxes_of(xy)
    hit = _box_hits(box, store.box)
    for ni in skip:
        hit[:, store.start[ni] : store.start[ni + 1]] = False
    ri, cj = np.nonzero(hit)  # pyright: ignore[reportUnknownVariableType]
    if ri.size == 0:  # pyright: ignore[reportUnknownMemberType]
        return 0
    if ri.size <= FEW:  # pyright: ignore[reportUnknownMemberType]
        return sum(_crosses(edges[r], store.edges[c]) for r, c in zip(ri.tolist(), cj.tolist(), strict=True))  # pyright: ignore[reportUnknownMemberType]
    return int(_cross_flags(xy[ri], store.xy[cj]).sum())  # pyright: ignore[reportUnknownArgumentType]


def _count_pairs(first: Sequence[tuple[int, Edge]], second: Sequence[tuple[int, Edge]] | None = None) -> int:
    """Crossing pairs between edges of different nets: all pairs of ``first`` with ``second``, or, without
    ``second``, the unordered pairs inside ``first``. Edges come as ``(net, edge)``."""
    if not first or (second is not None and not second):
        return 0
    if second is None and len(first) < 2:
        return 0
    xa = _coords([e for _, e in first])
    na = np.array([ni for ni, _ in first], dtype=np.int64)
    if second is None:
        xb, nb = xa, na
    else:
        xb = _coords([e for _, e in second])
        nb = np.array([ni for ni, _ in second], dtype=np.int64)
    hit = _box_hits(_boxes_of(xa), _boxes_of(xb))
    if second is None:
        hit = np.triu(hit, 1)  # pyright: ignore[reportUnknownMemberType]
    hit &= na[:, None] != nb[None, :]
    ri, cj = np.nonzero(hit)  # pyright: ignore[reportUnknownVariableType]
    if ri.size == 0:  # pyright: ignore[reportUnknownMemberType]
        return 0
    if ri.size <= FEW:  # pyright: ignore[reportUnknownMemberType]
        ea, eb = [e for _, e in first], [e for _, e in (first if second is None else second)]
        return sum(_crosses(ea[r], eb[c]) for r, c in zip(ri.tolist(), cj.tolist(), strict=True))  # pyright: ignore[reportUnknownMemberType]
    return int(_cross_flags(xa[ri], xb[cj]).sum())  # pyright: ignore[reportUnknownArgumentType]


BLOCK = 256


def _crossing_blocks(store: EdgeStore) -> Iterator[tuple[NDArray[np.int64], NDArray[np.int64]]]:
    """Index arrays ``(i, j)`` of every crossing edge pair with ``net[i] < net[j]``, in row-major order.

    The broad phase sweeps in blocks of ``BLOCK`` rows against the columns that can reach them (sorted by the
    left bound), the exact test is vectorised.
    """
    m = len(store.edges)
    if m < 2:
        return
    order = np.argsort(store.box[:, 0], kind="stable")  # pyright: ignore[reportUnknownMemberType]
    left = store.box[order, 0]
    for lo in range(0, m, BLOCK):
        hi = min(m, lo + BLOCK)
        sub = store.box[lo:hi]
        # columns whose left bound is at most the largest right bound of the block
        stop = int(np.searchsorted(left, sub[:, 2].max(), side="right"))  # pyright: ignore[reportUnknownMemberType]
        cols = np.sort(order[:stop])  # pyright: ignore[reportUnknownMemberType]
        hit = _box_hits(sub, store.box[cols]) & (store.net[lo:hi, None] < store.net[None, cols])
        ri, cj = np.nonzero(hit)  # pyright: ignore[reportUnknownVariableType]
        if ri.size == 0:  # pyright: ignore[reportUnknownMemberType]
            continue
        i = ri + lo  # pyright: ignore[reportUnknownVariableType]
        j = cols[cj]
        ok = _cross_flags(store.xy[i], store.xy[j])  # pyright: ignore[reportUnknownArgumentType]
        yield i[ok], j[ok]  # pyright: ignore[reportUnknownVariableType]


def _count_all(store: EdgeStore) -> int:
    return sum(int(i.size) for i, _ in _crossing_blocks(store))


def _all_crossings(store: EdgeStore) -> dict[tuple[int, int], list[tuple[int, int]]]:
    """Crossing edge index pairs per net pair ``(a, b)``, ``a < b``, in edge order."""
    out: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for i, j in _crossing_blocks(store):
        for a, b, na, nb in zip(
            i.tolist(), j.tolist(), store.net[i].tolist(), store.net[j].tolist(), strict=True
        ):
            out.setdefault((na, nb), []).append((a, b))
    return out


def _intersection(e: Edge, f: Edge) -> Point:
    """Crossing point of two properly crossing segments, each coordinate rounded half to even."""
    dx, dy = e[2] - e[0], e[3] - e[1]
    ex, ey = f[2] - f[0], f[3] - f[1]
    den = dx * ey - dy * ex
    num = (f[0] - e[0]) * ey - (f[1] - e[1]) * ex
    if den < 0:
        den, num = -den, -num
    return (e[0] + div_round(num * dx, den), e[1] + div_round(num * dy, den))


@dataclass(frozen=True)
class CrossState(RuleState):
    pose: tuple[Pose, ...]
    centres: tuple[tuple[Point, ...], ...]
    net_names: tuple[str, ...]
    net_pads: tuple[tuple[tuple[int, int], ...], ...]
    row_nets: Mapping[int, tuple[int, ...]]
    edges: tuple[tuple[Edge, ...], ...]
    store: EdgeStore
    weight: float
    every_n: int
    fps: tuple[Any, ...]
    keys: tuple[str, ...]
    refs: tuple[str, ...]
    locked: tuple[bool, ...]
    classes: tuple[str, ...]
    norm: int
    """Routable nets (at least 1): the divisor of the crossing count."""
    total: list[int] = field(default_factory=lambda: [])
    """One-slot cache of the full crossing count of this state."""


def build_state(static: BoardStatic, placement: Placement, ctx: RuleContext) -> CrossState:
    nets, _ = routable_nets(static, ctx)
    pose = poses(placement)
    centres = tuple(pad_centres(fp, pose[i]) for i, fp in enumerate(static.footprints))
    net_pads = tuple(tuple(p) for _, p in nets)
    row_nets: dict[int, list[int]] = {}
    for ni, pads in enumerate(net_pads):
        for row in sorted({r for r, _ in pads}):
            row_nets.setdefault(row, []).append(ni)
    edges = tuple(net_edges(p, centres) for p in net_pads)
    comps = fact_components(ctx.facts)
    classes = tuple(str(comps.get(fp.key, {}).get("package_class", "unknown")) for fp in static.footprints)
    return CrossState(
        pose,
        centres,
        tuple(n for n, _ in nets),
        net_pads,
        {r: tuple(v) for r, v in row_nets.items()},
        edges,
        EdgeStore.build(edges),
        ctx.weight,
        int(ctx.param("every_n", PARAMS)),
        static.footprints,
        tuple(fp.key for fp in static.footprints),
        tuple(fp.ref for fp in static.footprints),
        tuple(bool(v) for v in placement.locked.tolist()),
        classes,
        max(1, len(nets)),
    )


def full_count(state: CrossState) -> int:
    if not state.total:
        state.total.append(_count_all(state.store))
    return state.total[0]


def _changed(
    state: CrossState, move: Move
) -> tuple[dict[int, tuple[Point, ...]], dict[int, tuple[Edge, ...]]]:
    new_centres: dict[int, tuple[Point, ...]] = {}
    for k, row in enumerate(move.rows):
        new_centres[row] = pad_centres(state.fps[row], (move.x[k], move.y[k], move.rot[k], move.side[k]))
    merged = [new_centres.get(r, state.centres[r]) for r in range(len(state.centres))]
    affected = sorted({ni for row in move.rows for ni in state.row_nets.get(row, ())})
    return new_centres, {ni: net_edges(state.net_pads[ni], merged) for ni in affected}


def _delta_count(state: CrossState, new_edges: Mapping[int, tuple[Edge, ...]]) -> int:
    """Change of the crossing count. Edges a net keeps (same end points and parts) cross the same things
    before and after, so only the edges that changed are counted, against the rest of the board and
    against the edges the affected nets keep."""
    skip = set(new_edges)
    gone: list[tuple[int, Edge]] = []
    added: list[tuple[int, Edge]] = []
    kept: list[tuple[int, Edge]] = []
    for ni in sorted(new_edges):
        was, now = Counter(state.edges[ni]), Counter(new_edges[ni])
        gone.extend((ni, e) for e in (was - now).elements())
        added.extend((ni, e) for e in (now - was).elements())
        kept.extend((ni, e) for e in (was & now).elements())
    if not gone and not added:
        return 0
    against = _count_against(state.store, [e for _, e in added], skip) - _count_against(
        state.store, [e for _, e in gone], skip
    )
    within = _count_pairs(added) + _count_pairs(added, kept) - _count_pairs(gone) - _count_pairs(gone, kept)
    return against + within


class Cross:
    id = "CROSS"
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()
    every_n = 50
    """The declared default of the ``every_n`` parameter; ``every_n_of`` gives the value in force."""

    def every_n_of(self, state: RuleState) -> int:
        assert isinstance(state, CrossState)
        return state.every_n

    def total_cost(self, state: RuleState) -> float:
        """Weighted cost of a state by full evaluation (cached), for callers that ask every n moves."""
        assert isinstance(state, CrossState)
        return state.weight * full_count(state) / state.norm

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        s = build_state(static, placement, ctx)
        pairs = _all_crossings(s.store)
        total = sum(len(v) for v in pairs.values())
        s.total.append(total)
        if total == 0:
            return []
        ranked = sorted(pairs, key=lambda k: (-len(pairs[k]), s.net_names[k[0]], s.net_names[k[1]]))
        detail: list[dict[str, Any]] = []
        for a, b in ranked[:TOP_PAIRS]:
            hits = pairs[(a, b)]
            rows = sorted({r for i, j in hits for e in (s.store.edges[i], s.store.edges[j]) for r in e[4:6]})
            keys = sorted({s.keys[r] for r in rows})
            at = _intersection(s.store.edges[hits[0][0]], s.store.edges[hits[0][1]])
            detail.append(
                {
                    "nets": [s.net_names[a], s.net_names[b]],
                    "count": len(hits),
                    "refs": [s.refs[s.keys.index(k)] for k in keys],
                    "at": [at[0], at[1]],
                    "fix": self._fixes(s, tuple(s.keys.index(k) for k in keys)),
                }
            )
        first = detail[0]
        names = sorted({n for a, b in pairs for n in (s.net_names[a], s.net_names[b])})
        top_nets = tuple(dict.fromkeys(n for d in detail for n in d["nets"]))
        return [
            Violation(
                self.id,
                (),
                (),
                "total",
                total,
                None,
                "count",
                (int(first["at"][0]), int(first["at"][1])),
                cost=total / s.norm,
                nets=top_nets[:TOP_PAIRS],
                extra={"pairs": detail, "pair_count": len(pairs), "nets_involved": len(names)},
            )
        ]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the nets with a ratsnest; the rule reports one total, so the fired count is the
        number of nets that cross another net."""
        nets, _ = routable_nets(static, ctx)
        return len(nets), sum(int(v.extra.get("nets_involved", 0)) for v in violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return build_state(static, placement, ctx)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, CrossState)
        _, new_edges = _changed(state, move)
        return Delta(0, 0, state.weight * _delta_count(state, new_edges) / state.norm)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, CrossState)
        new_centres, new_edges = _changed(state, move)
        pose, centres = list(state.pose), list(state.centres)
        for k, row in enumerate(move.rows):
            pose[row] = (move.x[k], move.y[k], move.rot[k], move.side[k])
            centres[row] = new_centres[row]
        edges = list(state.edges)
        for ni, es in new_edges.items():
            edges[ni] = es
        nxt = CrossState(
            tuple(pose),
            tuple(centres),
            state.net_names,
            state.net_pads,
            state.row_nets,
            tuple(edges),
            EdgeStore.build(edges),
            state.weight,
            state.every_n,
            state.fps,
            state.keys,
            state.refs,
            state.locked,
            state.classes,
            state.norm,
        )
        if state.total:
            nxt.total.append(state.total[0] + _delta_count(state, new_edges))
        return nxt

    def hint(self, v: Violation) -> str:
        pairs = v.extra.get("pairs", ())
        text = (
            f"{v.measured} ratsnest crossings between {v.extra.get('pair_count', 0)} net pairs "
            f"(cost {v.cost or 0.0:.4f}); a single-layer proxy, not a routing defect."
        )
        if pairs:
            worst = pairs[0]
            text += f" Worst: {worst['nets'][0]} x {worst['nets'][1]} ({worst['count']}x)."
        return text

    def fix_actions(self, v: Violation) -> list[FixAction]:
        out: list[FixAction] = []
        for pair in v.extra.get("pairs", ()):
            out.extend(FixAction(str(f["tool"]), dict(f["args"])) for f in pair["fix"])
            if len(out) >= 2:
                return out[:2]
        return out or [FixAction("run_placer", {"seed": 1})]

    def _fixes(self, s: CrossState, rows: Sequence[int]) -> list[dict[str, Any]]:
        """Fix candidates of one violation, evaluated against the state the violations come from."""
        cand = [r for r in rows if not s.locked[r]][:MAX_FIX_CANDIDATES]
        found: list[dict[str, Any]] = []
        for r in cand:
            if len(s.fps[r].pads) != 2:
                continue
            x, y, rot, side = s.pose[r]
            new_rot = (rot + 180_000) % 360_000
            mv = Move((r,), (x,), (y,), (new_rot,), (side,))
            if self.delta_cost(s, mv).soft < 0:
                found.append({"tool": "rotate", "args": {"ref": s.refs[r], "rot_deg": mdeg_to_deg(new_rot)}})
                if len(found) == 2:
                    return found
        for ai, a in enumerate(cand):
            for b in cand[ai + 1 :]:
                if s.classes[a] != s.classes[b] or s.classes[a] == "unknown" or s.pose[a][3] != s.pose[b][3]:
                    continue
                pa, pb = s.pose[a], s.pose[b]
                mv = Move((a, b), (pb[0], pa[0]), (pb[1], pa[1]), (pa[2], pb[2]), (pa[3], pb[3]))
                if self.delta_cost(s, mv).soft < 0:
                    found.append({"tool": "swap", "args": {"ref": s.refs[a], "target_ref": s.refs[b]}})
                    if len(found) == 2:
                        return found
        return found


REGISTRY.register(Cross())
