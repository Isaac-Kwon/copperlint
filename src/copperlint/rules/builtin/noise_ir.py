"""NOISE-IR: DC voltage drop from a supply source to each load, from a one-dimensional path model.

Only nets whose approved net class sets ``max_ir_drop_mv`` are judged, and only with currents the intent
gives: per-load ``current_a`` or the class's ``max_current_a`` (worst case, on every edge of every path).
There is no guessing: no source or no current means the net is listed as unknown and skipped.

The model is not a field solver. Each net's copper graph (``ctx.copper``) gets resistances, the
minimum-resistance path from the source to every load is taken, and the current on an edge is the sum of the
currents of the loads whose paths use it:

* track and arc pieces: ``R = rho * length / (width * thickness)``;
* via barrels: ``R = rho * h / (pi * (r_o^2 - r_i^2))``, ``r_o`` = drill / 2, ``r_i`` = ``r_o`` - plating;
* pads and touching copper: 0;
* a pour between two contacts of radii ``a`` and ``b`` at centre distance ``d``:
  ``R = (R_s / 2 pi) * arccosh((d^2 - a^2 - b^2) / (2 a b))`` with ``R_s = rho / thickness`` (two contacts in
  an infinite sheet: exact in 2-D, a lower bound for a finite pour); 0 when ``d <= a + b``.

``rho`` follows temperature, ``rho_20 (1 + alpha (T - 20))``. Path selection uses rounded nano-ohm weights;
the reported drop is recomputed on the chosen path with ``Decimal`` and rounded once, to a microvolt.
With ``include_return`` the drop on the ground net (source part's ground pad to the load part's ground pad)
is added. Parallel routes are ignored (a one-path model over-estimates a mesh); a pour with a neck is
under-estimated, and listed as unknown when a straight traversal leaves its island.

Copper thickness comes from the stack-up when the file has one, else ``copper_um_default``. Placement moves do
not move copper: ``delta_cost`` returns zero and the placer holds this rule at its start value.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any, Final, cast

import numpy as np
from numpy.typing import NDArray

from copperlint.copper import CopperModel, NetGraph
from copperlint.copper.kernels import Pt, segment_polygon_intervals
from copperlint.copper.values import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, Limit, Param, Priority, RuleContext, Tier, Unit, Violation
from copperlint.rules.builtin._intent import approved, as_map, resolve_token
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "NOISE-IR"
MV: Final[Unit] = "mV"
"""Reported in mV; the integer ``measured`` is in microvolts (``convert_measure`` divides by 1000)."""
_PI: Final = Decimal("3.14159265358979323846264338327950288419716939937510")
_PREC: Final = 40
_INF: Final = 1 << 62
_MIN_RADIUS_NM: Final = 1_000
_TRACK_FALLBACK_RADIUS_NM: Final = 25_000

PARAMS: Mapping[str, Param] = {
    "max_ir_drop_mv": Param(
        -1.0,
        "mV",
        "no board-wide budget: -1 means a net is not judged unless its net class (or a limits entry on the "
        "net) sets one",
        minimum=0.0,
        keys=frozenset({"net"}),
        stricter="lower",
        board=False,
    ),
    "rho_20": Param(
        1.7241e-8,
        "ohm_m",
        "IEC 60028, annealed copper, 100 % IACS, at 20 degC",
        minimum=0.0,
    ),
    "alpha": Param(0.00393, "per_k", "IEC 60028, temperature coefficient of copper resistance", minimum=0.0),
    "temp_c": Param(
        20.0,
        "degc",
        "reference temperature of the cited resistivity; the owner may raise it for a hot board",
    ),
    "via_plating_um": Param(
        20.0,
        "um",
        "IPC-6012 Class 2 minimum average hole-wall copper (Class 3: 25)",
        minimum=0.0,
    ),
    "copper_um_default": Param(
        35.0,
        "um",
        "provisional default: 1 oz copper, used only when the file has no stack-up thickness",
        minimum=0.001,
    ),
    "include_return": Param(
        True,
        "flag",
        "provisional default: add the drop on the ground net between the source and load parts",
    ),
}


# --------------------------------------------------------------------------- resistance model


@dataclass(frozen=True, slots=True)
class _Material:
    rho: Decimal
    """Resistivity in ohm metres at the model temperature."""
    plating_nm: int
    thickness_nm: tuple[int, ...]
    """Copper thickness per copper layer, nm."""
    default_used: bool

    @property
    def k_edge(self) -> Decimal:
        """``rho`` expressed for lengths in nm and result in nano-ohm: ``rho * 1e18``."""
        return self.rho * Decimal(10) ** 18


def _material(static: BoardStatic, cm: CopperModel, ctx: RuleContext) -> _Material:
    with localcontext() as dc:
        dc.prec = _PREC
        rho20 = Decimal(str(float(ctx.param("rho_20", PARAMS))))
        alpha = Decimal(str(float(ctx.param("alpha", PARAMS))))
        temp = Decimal(str(float(ctx.param("temp_c", PARAMS))))
        rho = rho20 * (1 + alpha * (temp - 20))
    default_nm = mm_to_nm(float(ctx.param("copper_um_default", PARAMS)) / 1000)
    st = static.stackup
    thick: list[int] = []
    used = False
    for layer in st.layers:
        if layer.kind != "copper":
            continue
        if st.from_file and layer.thickness is not None:
            thick.append(layer.thickness)
        else:
            thick.append(default_nm)
            used = True
    if len(thick) != len(cm.layers):
        thick = [default_nm] * len(cm.layers)
        used = True
    plating = mm_to_nm(float(ctx.param("via_plating_um", PARAMS)) / 1000)
    return _Material(rho, plating, tuple(thick), used)


def _round_ohm(x: Decimal) -> int:
    return int(x.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _acosh(x: Decimal) -> Decimal:
    return (x + (x * x - 1).sqrt()).ln()


def _spread_exact(mat: _Material, layer: int, d2: int, ra: int, rb: int) -> int:
    """Spreading resistance between two contacts in an infinite sheet, nano-ohm (Decimal, half-even)."""
    if d2 <= (ra + rb) ** 2:
        return 0
    with localcontext() as dc:
        dc.prec = _PREC
        x = Decimal(d2 - ra * ra - rb * rb) / Decimal(2 * ra * rb)
        t = Decimal(mat.thickness_nm[layer])
        return _round_ohm(mat.k_edge / (t * 2 * _PI) * _acosh(x))


class _NetModel:
    """Resistances of one net's copper graph and the minimum-resistance search over it."""

    def __init__(self, cm: CopperModel, g: NetGraph, mat: _Material) -> None:
        self.cm, self.g, self.mat = cm, g, mat
        self._edge_r: list[int] | None = None
        self._radius: dict[int, int] = {}
        self._area_cache: dict[int, tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.int64]]] = {}

    # --- per edge

    def edge_r(self, e: int) -> int:
        if self._edge_r is None:
            self._edge_r = [self._compute_edge(i) for i in range(len(self.g.edges))]
        return self._edge_r[e]

    def _compute_edge(self, e: int) -> int:
        ed = self.g.edges[e]
        m = self.mat
        with localcontext() as dc:
            dc.prec = _PREC
            if ed.kind in ("track", "arc"):
                if ed.width <= 0 or ed.length == 0:
                    return 0
                t = m.thickness_nm[ed.layer]
                return _round_ohm(m.k_edge * Decimal(ed.length) / (Decimal(ed.width) * Decimal(t)))
            if ed.kind == "via":
                via = self.cm.via_by_id(ed.item)
                if via is None:
                    return 0
                return self._barrel(via.drill, ed.length)
            if ed.kind == "barrel":
                pad = self.cm.static.footprints[self.g.node_pad[ed.a].fp].pads[self.g.node_pad[ed.a].pad]
                if pad.drill is None:
                    return 0
                return self._barrel(min(pad.drill), ed.length)
        return 0  # contact: copper touching copper

    def _barrel(self, drill: int, h: int) -> int:
        if h == 0:
            return 0
        m = self.mat
        ro2 = Decimal(drill) / 2
        ri = max(ro2 - m.plating_nm, Decimal(0))
        area = _PI * (ro2 * ro2 - ri * ri)
        if area <= 0:
            return 0
        return _round_ohm(m.k_edge * Decimal(h) / area)

    # --- pours

    def radius(self, n: int) -> int:
        """Contact radius of a graph node: via size / 2, pad equal-area radius, track width / 2."""
        r = self._radius.get(n)
        if r is not None:
            return r
        g, nid = self.g, self.g.nid[n]
        if nid.startswith("V:"):
            via = self.cm.via_by_id(nid[2:].rsplit("@", 1)[0])
            r = via.size // 2 if via is not None else _TRACK_FALLBACK_RADIUS_NM
        elif n in g.node_pad:
            ring = self.cm.pad(g.node_pad[n]).ring
            r = int(math.sqrt(abs(ring.area2()) / 2 / math.pi))
        else:
            widths = [g.edges[e].width for _, _, e in g.adj[n] if g.edges[e].kind in ("track", "arc")]
            r = max(widths) // 2 if widths else _TRACK_FALLBACK_RADIUS_NM
        r = max(r, _MIN_RADIUS_NM)
        self._radius[n] = r
        return r

    def _arrays(self, a: int) -> tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.int64]]:
        hit = self._area_cache.get(a)
        if hit is None:
            mem = self.g.areas[a].members
            hit = (
                np.array([self.g.nx[n] for n in mem], dtype=np.int64),
                np.array([self.g.ny[n] for n in mem], dtype=np.int64),
                np.array([self.radius(n) for n in mem], dtype=np.int64),
            )
            self._area_cache[a] = hit
        return hit

    def _area_costs(self, a: int, u: int) -> list[int]:
        """Resistance from node ``u`` to every member of area ``a`` (nano-ohm, rounded), search weights."""
        area = self.g.areas[a]
        if area.kind != "island":
            return [0] * len(area.members)
        xs, ys, rs = self._arrays(a)
        ux, uy, ur = self.g.nx[u], self.g.ny[u], self.radius(u)
        dx = (xs - ux).astype(np.float64)
        dy = (ys - uy).astype(np.float64)
        d2 = dx * dx + dy * dy
        rr = rs.astype(np.float64)
        s = rr + ur
        far = d2 > s * s
        out = np.zeros(len(rs), dtype=np.float64)
        if far.any():
            d2f, rrf = d2[far], rr[far]
            x = np.maximum((d2f - rrf * rrf - float(ur) ** 2) / (2.0 * rrf * ur), 1.0)
            t = float(self.mat.thickness_nm[area.layer])
            k = float(self.mat.k_edge) / (t * 2.0 * math.pi)
            out[far] = np.rint(k * np.arccosh(x))
        return [int(v) for v in out.tolist()]

    # --- search

    def search(
        self, sources: Sequence[int], targets: Mapping[int, int], want: int
    ) -> tuple[dict[int, tuple[int, int]], dict[int, int]]:
        """Dijkstra on nano-ohm weights from ``sources`` until ``want`` target groups were reached.

        ``targets`` maps a node to its group (a load). Returns ``(pred, reached)``: ``pred[v] = (u, step)``
        with ``step >= 0`` an edge index and ``step < 0`` the area ``-step - 1``; ``reached[group] = node``.
        """
        g = self.g
        nid = g.nid
        dist: dict[int, int] = {}
        pred: dict[int, tuple[int, int]] = {}
        heap: list[tuple[int, str, int]] = []
        for s in sources:
            dist[s] = 0
            heap.append((0, nid[s], s))
        heapq.heapify(heap)
        done: set[int] = set()
        reached: dict[int, int] = {}
        while heap and len(reached) < want:
            d, _, u = heapq.heappop(heap)
            if u in done:
                continue
            done.add(u)
            grp = targets.get(u)
            if grp is not None and grp not in reached:
                reached[grp] = u
                if len(reached) >= want:
                    break
            for v, _w, e in g.adj[u]:
                if v in done:
                    continue
                nd = d + self.edge_r(e)
                old = dist.get(v, _INF)
                if nd < old:
                    dist[v] = nd
                    pred[v] = (u, e)
                    heapq.heappush(heap, (nd, nid[v], v))
                elif nd == old and nid[u] < nid[pred[v][0]]:
                    pred[v] = (u, e)
            for a in g.node_areas[u]:
                mem = g.areas[a].members
                costs = self._area_costs(a, u)
                for v, c in zip(mem, costs, strict=True):
                    if v == u or v in done:
                        continue
                    nd = d + c
                    old = dist.get(v, _INF)
                    if nd < old:
                        dist[v] = nd
                        pred[v] = (u, -a - 1)
                        heapq.heappush(heap, (nd, nid[v], v))
                    elif nd == old and nid[u] < nid[pred[v][0]]:
                        pred[v] = (u, -a - 1)
        return pred, reached


@dataclass(frozen=True, slots=True)
class _Step:
    kind: str
    """``track``, ``arc``, ``via``, ``barrel``, ``contact`` or ``zone`` / ``pad`` (straight traversal)."""
    key: tuple[int, int, int]
    """Identity for current sharing: edge index (or ``-area - 1``) and the node pair."""
    r_nohm: int
    layer: int
    width: int
    item: str
    a: int
    b: int


def _path_steps(
    nm: _NetModel, pred: Mapping[int, tuple[int, int]], dst: int, sources: set[int]
) -> list[_Step]:
    g = nm.g
    steps: list[_Step] = []
    v = dst
    while v not in sources:
        u, st = pred[v]
        if st >= 0:
            ed = g.edges[st]
            steps.append(
                _Step(ed.kind, (st, min(u, v), max(u, v)), nm.edge_r(st), ed.layer, ed.width, ed.item, u, v)
            )
        else:
            area = g.areas[-st - 1]
            if area.kind == "island":
                d2 = (g.nx[u] - g.nx[v]) ** 2 + (g.ny[u] - g.ny[v]) ** 2
                r = _spread_exact(nm.mat, area.layer, d2, nm.radius(u), nm.radius(v))
                steps.append(_Step("zone", (st, min(u, v), max(u, v)), r, area.layer, 0, area.id, u, v))
            else:
                steps.append(_Step("pad", (st, min(u, v), max(u, v)), 0, area.layer, 0, area.id, u, v))
        v = u
    steps.reverse()
    return steps


# --------------------------------------------------------------------------- intent and facts


@dataclass(frozen=True, slots=True)
class _Load:
    token: str
    pads: tuple[PadRef, ...]
    current: Decimal | None


@dataclass(frozen=True, slots=True)
class _Contribution:
    net: str
    step: _Step
    nv: Decimal
    """Voltage drop of this step in nanovolts."""


@dataclass(frozen=True, slots=True)
class _Drop:
    load: _Load
    supply: tuple[_Contribution, ...]
    ret: tuple[_Contribution, ...]
    return_net: str | None

    @property
    def total_nv(self) -> Decimal:
        return sum((c.nv for c in (*self.supply, *self.ret)), Decimal(0))


def _pin(static: BoardStatic, intent: Mapping[str, Any], token: str) -> tuple[int, int] | None:
    """``(footprint row, pad index)`` of a pin token ``<ref>.<pad>``; ``None`` when it names nothing."""
    ref, dot, number = token.rpartition(".")
    if not dot or not ref:
        return None
    row = resolve_token(static, intent, ref)
    if row is None:
        return None
    for i, pad in enumerate(static.footprints[row].pads):
        if pad.number == number:
            return row, i
    return None


def _dec(x: object) -> Decimal:
    return Decimal(str(x))


def _source(
    static: BoardStatic,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    net: str,
    roles: Mapping[str, str],
) -> tuple[int, int] | None:
    token = entry.get("source")
    if isinstance(token, str):
        hit = _pin(static, intent, token)
        if hit is not None and static.footprints[hit[0]].pads[hit[1]].net == net:
            return hit
        return None
    pads = [(r, i) for r, fp in enumerate(static.footprints) for i, p in enumerate(fp.pads) if p.net == net]
    out = [rp for rp in pads if static.footprints[rp[0]].pads[rp[1]].pintype == "power_out"]
    if len(out) == 1:
        return out[0]
    conn = [rp for rp in pads if roles.get(static.footprints[rp[0]].key) == "connector"]
    return conn[0] if len(conn) == 1 else None


def _loads(
    static: BoardStatic,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    net: str,
    roles: Mapping[str, str],
    source: tuple[int, int],
    ctx: RuleContext,
) -> list[_Load]:
    out: list[_Load] = []
    given = entry.get("loads")
    if isinstance(given, list) and given:
        for item in cast("list[Any]", given):
            token = str(as_map(item).get("pin", ""))
            hit = _pin(static, intent, token)
            if hit is None or static.footprints[hit[0]].pads[hit[1]].net != net:
                ctx.unknown("other", f"NOISE-IR {net}: load pin {token} is not a pad of the net")
                continue
            out.append(_Load(_token(static, hit), (PadRef(*hit),), _dec(as_map(item).get("current_a", 0))))
        return out
    for row, fp in enumerate(static.footprints):
        if roles.get(fp.key) != "ic":
            continue
        for i, pad in enumerate(fp.pads):
            if pad.net == net and pad.pintype == "power_in" and (row, i) != source:
                out.append(_Load(_token(static, (row, i)), (PadRef(row, i),), None))
    return out


def _token(static: BoardStatic, rp: tuple[int, int]) -> str:
    fp = static.footprints[rp[0]]
    return f"{fp.ref}.{fp.pads[rp[1]].number}"


def _discriminator_pin(static: BoardStatic, ref: PadRef) -> str:
    fp = static.footprints[ref.fp]
    return f"{fp.key}#{fp.pads[ref.pad].number}"


# --------------------------------------------------------------------------- one net


def _drops_on(
    nm: _NetModel,
    net: str,
    sources: Sequence[PadRef],
    loads: Sequence[_Load],
    load_pads: Sequence[Sequence[PadRef]],
    worst: Decimal | None,
    ctx: RuleContext,
    tag: str,
) -> list[tuple[_Contribution, ...] | None]:
    """Per load, the contributions along its minimum-resistance path (``None``: not connected)."""
    g = nm.g
    src_nodes = g.nodes_of(sources)
    targets: dict[int, int] = {}
    for gi, pads in enumerate(load_pads):
        for n in g.nodes_of(pads):
            targets[n] = gi
    if not src_nodes or not targets:
        return [None] * len(loads)
    pred, reached = nm.search(src_nodes, targets, len(set(targets.values())))
    sset = set(src_nodes)
    paths: list[list[_Step] | None] = []
    for gi in range(len(load_pads)):
        node = reached.get(gi)
        paths.append(None if node is None else _path_steps(nm, pred, node, sset))
    # current on a step: sum over the loads whose paths use it, or the worst case on every step
    use: dict[tuple[int, int, int], Decimal] = {}
    for path, load in zip(paths, loads, strict=True):
        if path is None or load.current is None:
            continue
        for s in path:
            use[s.key] = use.get(s.key, Decimal(0)) + load.current
    out: list[tuple[_Contribution, ...] | None] = []
    for path in paths:
        if path is None:
            out.append(None)
            continue
        rows: list[_Contribution] = []
        for s in path:
            cur = worst if worst is not None else use.get(s.key, Decimal(0))
            rows.append(_Contribution(net, s, Decimal(s.r_nohm) * cur))
            if s.kind == "zone" and _leaves_island(nm, s):
                ctx.unknown("NOISE-IR:pour_neck", f"{tag}: a pour traversal on {s.item} leaves the island")
        out.append(tuple(rows))
    return out


def _leaves_island(nm: _NetModel, s: _Step) -> bool:
    isl = next((i for i in nm.g.islands if i.id == s.item), None)
    if isl is None:
        return False
    pa: Pt = (nm.g.nx[s.a], nm.g.ny[s.a])
    pb: Pt = (nm.g.nx[s.b], nm.g.ny[s.b])
    iv = segment_polygon_intervals(pa, pb, isl.ring)
    return not (len(iv) == 1 and iv[0][0] == 0 and iv[0][1] == 1)


# --------------------------------------------------------------------------- rule


class NoiseIr(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks"})
    invariants = frozenset({"translation", "rename", "local"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        return self._run(static, placement, routing, intent, ctx)[0]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the loads that got a drop (net, load pin); fired = those over their limit."""
        return self._run(static, placement, routing, intent, ctx)[1], len(violations)

    def _run(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> tuple[list[Violation], int]:
        outer = ctx
        ctx = with_overrides(ctx, static, intent, PARAMS)
        # a net class that states a budget comes first, so the entry that sets a budget also supplies the
        # source and loads; the other classes judge their nets when a limits entry gives them one
        classes = approved(intent, "net_classes")
        entries = [e for e in classes if "max_ir_drop_mv" in e] + [
            e for e in classes if "max_ir_drop_mv" not in e
        ]
        budgets: dict[tuple[int, str], Limit] = {}
        for ei, entry in enumerate(entries):
            for net in sorted({str(n) for n in entry.get("nets") or ()}):
                ref = ctx.limit_for("max_ir_drop_mv", PARAMS, (net_key(net),))
                if float(ref.value) >= 0:
                    budgets[(ei, net)] = ref
        if not budgets:
            outer.not_applicable("no net class sets max_ir_drop_mv")
            return [], 0
        plane = frozenset(str(n["name"]) for n in ctx.facts.get("nets") or () if n.get("plane_net"))
        cm: CopperModel = (
            ctx.copper
            if isinstance(ctx.copper, CopperModel)
            else CopperModel(static, placement, routing, plane_nets=plane)
        )
        mat = _material(static, cm, ctx)
        if mat.default_used:
            ctx.unknown(
                "NOISE-IR:copper_thickness_default",
                f"copper thickness {float(ctx.param('copper_um_default', PARAMS)):g} um assumed: "
                "the file has no stack-up thickness",
            )
        kinds = {str(n["name"]): str(n.get("kind", "")) for n in ctx.facts.get("nets") or ()}
        roles = {str(c["id"]): str(c.get("role", "")) for c in ctx.facts.get("components") or ()}
        include_return = bool(ctx.param("include_return", PARAMS))
        out: list[Violation] = []
        judged = 0
        seen: set[str] = set()
        for ei, entry in enumerate(entries):
            for net in sorted({str(n) for n in entry.get("nets") or ()}):
                if net in seen or (ei, net) not in budgets:
                    continue
                seen.add(net)
                vs, n = self._net(
                    static, cm, mat, intent, entry, net, kinds, roles, include_return, ctx, budgets[(ei, net)]
                )
                out.extend(vs)
                judged += n
        return out, judged

    def _net(
        self,
        static: BoardStatic,
        cm: CopperModel,
        mat: _Material,
        intent: Mapping[str, Any],
        entry: Mapping[str, Any],
        net: str,
        kinds: Mapping[str, str],
        roles: Mapping[str, str],
        include_return: bool,
        ctx: RuleContext,
        budget: Limit,
    ) -> tuple[list[Violation], int]:
        if net not in cm.net_names:
            ctx.unknown("NOISE-IR:unrouted", f"{net}: no pads or copper on the board")
            return [], 0
        src = _source(static, intent, entry, net, roles)
        if src is None:
            ctx.unknown(
                "NOISE-IR:no_source", f"{net}: no source pin (intent source, power_out pad, or one connector)"
            )
            return [], 0
        loads = _loads(static, intent, entry, net, roles, src, ctx)
        if not loads:
            ctx.unknown("NOISE-IR:no_load", f"{net}: no load pins")
            return [], 0
        worst: Decimal | None = None
        if any(ld.current is None for ld in loads):
            cap = entry.get("max_current_a")
            if isinstance(cap, bool) or not isinstance(cap, (int, float)):
                ctx.unknown("NOISE-IR:no_current", f"{net}: no load currents and no max_current_a")
                return [], 0
            worst = _dec(cap)
        limit_uv = int((_dec(budget.value) * 1000).to_integral_value(ROUND_HALF_EVEN))

        g = cm.net(net)
        nm = _NetModel(cm, g, mat)
        src_ref = PadRef(*src)
        supply = _drops_on(nm, net, [src_ref], loads, [ld.pads for ld in loads], worst, ctx, net)
        ground = _return_net(static, src, loads, kinds) if include_return else None
        back: list[tuple[_Contribution, ...] | None] = [None] * len(loads)
        ret_net: str | None = None
        if ground is not None:
            ret_net, src_pads, load_pads = ground
            gm = _NetModel(cm, cm.net(ret_net), mat)
            back = _drops_on(gm, ret_net, src_pads, loads, load_pads, worst, ctx, ret_net)
        judged = 0
        out: list[Violation] = []
        for ld, sup, ret in zip(loads, supply, back, strict=True):
            if sup is None:
                ctx.unknown(
                    "NOISE-IR:unrouted", f"{net}: load {ld.token} is not connected to the source by copper"
                )
                continue
            if ground is not None and ret is None:
                ctx.unknown("NOISE-IR:unrouted_return", f"{net}: no copper return path for load {ld.token}")
            drop = _Drop(ld, sup, ret or (), ret_net if ret is not None else None)
            judged += 1
            uv = int((drop.total_nv / 1000).to_integral_value(ROUND_HALF_EVEN))
            if uv > limit_uv:
                out.append(
                    self._violation(static, cm, mat, entry, net, src, drop, uv, limit_uv, worst, budget)
                )
        return out, judged

    def _violation(
        self,
        static: BoardStatic,
        cm: CopperModel,
        mat: _Material,
        entry: Mapping[str, Any],
        net: str,
        src: tuple[int, int],
        drop: _Drop,
        uv: int,
        limit_uv: int,
        worst: Decimal | None,
        budget: Limit,
    ) -> Violation:
        ld_ref = drop.load.pads[0]
        ld_fp = static.footprints[ld_ref.fp]
        src_fp = static.footprints[src[0]]
        rows = [*drop.supply, *drop.ret]
        total = drop.total_nv
        best = max(rows, key=lambda c: c.nv, default=None)
        dom: dict[str, Any] = {"share": 0, "kind": "none", "layer": "", "net": net, "item": "", "width_nm": 0}
        if best is not None and total > 0:
            dom = {
                "share": int((100 * best.nv / total).to_integral_value(ROUND_HALF_EVEN)),
                "kind": best.step.kind,
                "layer": cm.layers[best.step.layer] if best.step.layer >= 0 else "",
                "net": best.net,
                "item": best.step.item,
                "width_nm": best.step.width,
            }
        ids = sorted({(ld_fp.key, ld_fp.ref), (src_fp.key, src_fp.ref)})
        nets = (net,) if drop.return_net is None else (net, drop.return_net)
        centre = cm.pad(ld_ref).center
        cap = entry.get("max_current_a")
        return Violation(
            RULE_ID,
            tuple(i for i, _ in ids),
            tuple(r for _, r in ids),
            f"{net}|{_discriminator_pin(static, ld_ref)}",
            uv,
            limit_uv,
            MV,
            centre,
            cost=(uv - limit_uv) / limit_uv if limit_uv > 0 else 1.0,
            limit_ref=budget,
            side="bottom" if int(cm.placement.side[ld_ref.fp]) else "top",
            nets=nets,
            pins=(drop.load.token, _token(static, src)),
            extra={
                "load": drop.load.token,
                "source": _token(static, src),
                "worst_case_a": float(worst) if worst is not None else 0.0,
                "worst_case": worst is not None,
                "max_current_a": float(cap)
                if isinstance(cap, (int, float)) and not isinstance(cap, bool)
                else 0.0,
                "supply_uv": int(
                    (sum((c.nv for c in drop.supply), Decimal(0)) / 1000).to_integral_value(ROUND_HALF_EVEN)
                ),
                "return_uv": int(
                    (sum((c.nv for c in drop.ret), Decimal(0)) / 1000).to_integral_value(ROUND_HALF_EVEN)
                ),
                "dominant_share": dom["share"],
                "dominant_kind": dom["kind"],
                "dominant_layer": dom["layer"],
                "dominant_net": dom["net"],
                "dominant_item": dom["item"],
                "dominant_width_nm": dom["width_nm"],
                "copper": "default" if mat.default_used else "stack-up",
                "copper_um": mat.thickness_nm[0] / 1000,
            },
        )

    def hint(self, v: Violation) -> str:
        x = v.extra
        mv = v.measured / 1000
        limit = (v.limit or 0) / 1000
        kind = str(x["dominant_kind"])
        if kind in ("track", "arc"):
            where = f"the {nm_to_mm(int(x['dominant_width_nm'])):g} mm track on {x['dominant_layer']}"
        elif kind in ("via", "barrel"):
            where = "a via barrel" if kind == "via" else "a through-hole pad barrel"
        elif kind == "zone":
            where = f"the pour on {x['dominant_layer']}"
        else:
            where = "the path"
        net = str(x["dominant_net"])
        if net != (v.nets[0] if v.nets else net):
            where += f" of {net}"
        basis = (
            f"worst-case {x['worst_case_a']:g} A on all edges"
            if x["worst_case"]
            else "currents from the intent"
        )
        copper = "" if x["copper"] == "stack-up" else f", copper {x['copper_um']:g} um assumed"
        net_name = v.nets[0] if v.nets else ""
        return (
            f"{net_name} to {x['load'].replace('.', ' pin ', 1)}: {mv:.2f} mV (limit {limit:g}), "
            f"{x['dominant_share']} % in {where} ({basis}{copper}; 1-D model)."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        x = v.extra
        net = str(x["dominant_net"])
        kind = str(x["dominant_kind"])
        item = str(x["dominant_item"])
        if kind in ("track", "arc") and int(x["dominant_width_nm"]) > 0 and v.limit:
            width = nm_to_mm(int(x["dominant_width_nm"])) * v.measured / v.limit
            return [
                FixAction(
                    "widen_track",
                    {"uuid": item, "net": net, "width_mm": math.ceil(width * 100) / 100},
                )
            ]
        return [FixAction("reroute_hint", {"net": net})]


def _return_net(
    static: BoardStatic,
    src: tuple[int, int],
    loads: Sequence[_Load],
    kinds: Mapping[str, str],
) -> tuple[str, list[PadRef], list[list[PadRef]]] | None:
    """The ground net of the source part (exactly one), its pads, and each load part's pads on it."""
    src_fp = static.footprints[src[0]]
    grounds = sorted({p.net for p in src_fp.pads if p.net is not None and kinds.get(p.net) == "ground"})
    if len(grounds) != 1:
        return None
    gnd = grounds[0]
    src_pads = [PadRef(src[0], i) for i, p in enumerate(src_fp.pads) if p.net == gnd]
    load_pads: list[list[PadRef]] = []
    for ld in loads:
        fp = static.footprints[ld.pads[0].fp]
        load_pads.append([PadRef(ld.pads[0].fp, i) for i, p in enumerate(fp.pads) if p.net == gnd])
    if not any(load_pads):
        return None
    return gnd, src_pads, load_pads


REGISTRY.register(NoiseIr())
