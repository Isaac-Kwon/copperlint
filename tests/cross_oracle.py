"""Frozen copy of the first CROSS implementation (all-pairs numpy broad phase, Python exact test).

Only a test oracle: the differential tests compare the live rule against it. Never registered, never edited.

Original description. CROSS: crossings between the ratsnests of non-plane nets (single-layer proxy).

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

from collections.abc import Mapping, Sequence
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

PRIM_ABOVE = 64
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


def net_edges(rows_pads: Sequence[tuple[int, int]], centres: Sequence[Sequence[Point]]) -> tuple[Edge, ...]:
    pts = [centres[r][p] for r, p in rows_pads]
    out: list[Edge] = []
    for i, j in mst_pairs(pts):
        a, b = pts[i], pts[j]
        if a == b:
            continue  # coincident pads: a zero-length edge never crosses
        out.append((a[0], a[1], b[0], b[1], rows_pads[i][0], rows_pads[j][0]))
    return tuple(out)


def _boxes(edges: Sequence[Edge]) -> NDArray[np.int64]:
    arr = np.array([e[:4] for e in edges], dtype=np.int64).reshape(-1, 4)
    lo: NDArray[np.int64] = np.minimum(arr[:, :2], arr[:, 2:])
    hi: NDArray[np.int64] = np.maximum(arr[:, :2], arr[:, 2:])
    return np.concatenate((lo, hi), axis=1)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]


def _crosses(e: Edge, f: Edge) -> bool:
    return segments_cross((e[0], e[1]), (e[2], e[3]), (f[0], f[1]), (f[2], f[3]))


@dataclass(frozen=True, slots=True)
class EdgeStore:
    """All edges as flat arrays for the broad phase; ``net`` is the owning net index."""

    edges: tuple[Edge, ...]
    net: NDArray[np.int64]
    box: NDArray[np.int64]

    @staticmethod
    def build(per_net: Sequence[tuple[Edge, ...]]) -> EdgeStore:
        flat = [e for es in per_net for e in es]
        net = np.array([ni for ni, es in enumerate(per_net) for _ in es], dtype=np.int64)
        return EdgeStore(tuple(flat), net, _boxes(flat))


def _count_against(store: EdgeStore, edges: Sequence[Edge], skip: set[int]) -> int:
    """Crossings between ``edges`` and the stored edges whose net is not in ``skip``."""
    if not store.edges or not edges:
        return 0
    keep = ~np.isin(store.net, np.fromiter(skip, dtype=np.int64, count=len(skip)))  # pyright: ignore[reportUnknownMemberType]
    idx = np.nonzero(keep)[0]
    if idx.size == 0:
        return 0
    box = store.box[idx]
    count = 0
    for e, eb in zip(edges, _boxes(edges).tolist(), strict=True):
        hit = (box[:, 0] <= eb[2]) & (box[:, 2] >= eb[0]) & (box[:, 1] <= eb[3]) & (box[:, 3] >= eb[1])
        for k in idx[np.nonzero(hit)[0]].tolist():  # pyright: ignore[reportUnknownVariableType]
            if _crosses(e, store.edges[k]):  # pyright: ignore[reportUnknownArgumentType]
                count += 1
    return count


def _count_within(per_net: Mapping[int, tuple[Edge, ...]]) -> int:
    """Crossings between edges of different nets inside one group of nets."""
    flat = [(ni, e) for ni in sorted(per_net) for e in per_net[ni]]
    if len(flat) < 2:
        return 0
    box = _boxes([e for _, e in flat])
    count = 0
    for a in range(len(flat)):
        hit = (
            (box[a + 1 :, 0] <= box[a, 2])
            & (box[a + 1 :, 2] >= box[a, 0])
            & (box[a + 1 :, 1] <= box[a, 3])
            & (box[a + 1 :, 3] >= box[a, 1])
        )
        for off in np.nonzero(hit)[0].tolist():
            b = a + 1 + off
            if flat[a][0] != flat[b][0] and _crosses(flat[a][1], flat[b][1]):
                count += 1
    return count


def _all_crossings(store: EdgeStore) -> dict[tuple[int, int], list[tuple[int, int]]]:
    """Crossing edge index pairs per net pair ``(a, b)``, ``a < b``, in edge order."""
    m = len(store.edges)
    out: dict[tuple[int, int], list[tuple[int, int]]] = {}
    block = 256
    for lo in range(0, m, block):
        hi = min(m, lo + block)
        sub = store.box[lo:hi]
        hit = (
            (sub[:, None, 0] <= store.box[None, :, 2])
            & (sub[:, None, 2] >= store.box[None, :, 0])
            & (sub[:, None, 1] <= store.box[None, :, 3])
            & (sub[:, None, 3] >= store.box[None, :, 1])
            & (store.net[lo:hi, None] < store.net[None, :])
        )
        for ri, cj in np.argwhere(hit).tolist():  # pyright: ignore[reportUnknownMemberType]
            i, j = lo + ri, cj
            if _crosses(store.edges[i], store.edges[j]):
                out.setdefault((int(store.net[i]), int(store.net[j])), []).append((i, j))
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
        state.total.append(sum(len(v) for v in _all_crossings(state.store).values()))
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
    skip = set(new_edges)
    old = {ni: state.edges[ni] for ni in new_edges}
    new_total = _count_within(new_edges) + sum(
        _count_against(state.store, es, skip) for es in new_edges.values()
    )
    old_total = _count_within(old) + sum(_count_against(state.store, es, skip) for es in old.values())
    return new_total - old_total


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
