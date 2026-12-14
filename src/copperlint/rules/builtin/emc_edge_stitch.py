"""EMC-EDGE-STITCH: a via fence along the board edge where the ground pours reach it.

Where ground pours on two or more copper layers run out to the board edge, the edge is a slot antenna unless
vias of the ground net tie the layers together at least every ``lambda / 20`` of the highest frequency of
concern (a fence). The rule is judged only when the board names that frequency (``max_freq_mhz``) or the pitch
(``pitch_mm``); without either it is not applicable. The default pitch is ``lambda / 20`` with
``lambda = c / (f * sqrt(er))`` (``er`` 4.2, FR-4; about 3 mm at 2.45 GHz).

The rule walks the outer outline (cut-outs are not walked) counter-clockwise from its lowest-left vertex at
``sample_mm``. A sample is on a fenced edge when, within ``band_mm`` inside the outline, a pour of the ground
net exists on at least two copper layers. The fence vias are the vias of the net within ``band_mm`` plus the
via radius of the outline that span at least two layers carrying a pour of the net; each is projected on the
outline (arc length of its nearest point). Along each maximal run of fenced samples, a gap between consecutive
projected vias (and from either end of the run to the nearest via) longer than the pitch is one finding: the
gap midpoint on the edge is the position, the gap length the measure. The cost is ``(gap - pitch)`` over the
board's part size constant.

A layer whose ground pour is hatched or holds no fill is not judged and is reported as unknown (ask the user
to refill it); the rule never refills. Routed-only; ``delta_cost`` is zero.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isqrt
from typing import Any

import numpy as np

from copperlint.copper import CopperModel
from copperlint.copper.kernels import GridIndex, Ring, foot_on_segment, isqrt_round
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin import _stitch as st
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._soft_common import courtyard_l0
from copperlint.rules.params import with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "EMC-EDGE-STITCH"
LIGHT_M_PER_S = 299_792_458

PARAMS: Mapping[str, Param] = {
    "max_freq_mhz": Param(
        0.0,
        "MHz",
        "highest frequency of concern (a declaration of the board, not a number to guess); 0 = not given, "
        "then the rule needs pitch_mm",
        minimum=0.0,
    ),
    "pitch_mm": Param(
        0.0,
        "mm",
        "fence via pitch; 0 = lambda / 20 of max_freq_mhz (lambda = c / (f * sqrt(er)); about 3 mm at "
        "2.45 GHz on FR-4; the common rule of thumb for a stitching fence, candidates-citations M31 / A23)",
        minimum=0.0,
        stricter="lower",
    ),
    "er": Param(
        4.2,
        "ratio",
        "relative permittivity for the wavelength (FR-4 laminate, as the stack-up default)",
        minimum=1.0,
    ),
    "band_mm": Param(
        2.0,
        "mm",
        "(heuristic) how far inside the outline a pour counts as reaching the edge and a via counts "
        "as part of its fence",
        minimum=0.0,
    ),
    "sample_mm": Param(
        0.5,
        "mm",
        "(heuristic) step of the walk along the outline and of the pour raster",
        minimum=0.1,
    ),
}


def fence_pitch(max_freq_mhz: float, pitch_mm: float, er: float) -> int:
    """Pitch in nm: ``pitch_mm`` if given, else lambda / 20 of ``max_freq_mhz`` in integers; 0 if neither."""
    if pitch_mm > 0:
        return mm_to_nm(pitch_mm)
    if max_freq_mhz <= 0:
        return 0
    f_hz = max(round(max_freq_mhz * 1_000_000), 1)
    er_ppm = max(round(er * 1_000_000), 1)
    # lambda0 [nm] = c [m/s] * 1e9 / f; sqrt(er) = isqrt(er_ppm * 1e6) / 1e6
    return (LIGHT_M_PER_S * 1_000_000_000 * 1_000_000) // (f_hz * 20 * isqrt(er_ppm * 1_000_000))


@dataclass(frozen=True, slots=True)
class _Gap:
    net: str
    start: int
    gap: int
    pitch: int
    at: tuple[int, int]
    vias: int
    limit: Limit


@dataclass(frozen=True, slots=True)
class _Result:
    gaps: tuple[_Gap, ...]
    checked: int
    l0: int


_MEMO: list[tuple[tuple[object, ...], _Result]] = []


class _Edge:
    """The outer outline as a counter-clockwise closed path from its lowest-left vertex, with arc lengths."""

    def __init__(self, poly: Ring) -> None:
        pts = [p for k, p in enumerate(poly.pts) if p != poly.pts[k - 1]]
        if poly.area2() < 0:
            pts.reverse()
        first = pts.index(min(pts))
        self.pts = pts[first:] + pts[:first]
        n = len(self.pts)
        self.lens = [
            isqrt_round(
                (self.pts[(k + 1) % n][0] - self.pts[k][0]) ** 2
                + (self.pts[(k + 1) % n][1] - self.pts[k][1]) ** 2
            )
            for k in range(n)
        ]
        self.cum = [0]
        for ln in self.lens:
            self.cum.append(self.cum[-1] + ln)
        self.total = self.cum[-1]

    def at(self, s: int) -> tuple[int, int]:
        s %= max(self.total, 1)
        k = min(bisect_right(self.cum, s) - 1, len(self.pts) - 1)
        a, b = self.pts[k], self.pts[(k + 1) % len(self.pts)]
        ln = max(self.lens[k], 1)
        t = s - self.cum[k]
        return a[0] + (b[0] - a[0]) * t // ln, a[1] + (b[1] - a[1]) * t // ln

    def project(self, index: GridIndex, p: tuple[int, int], reach: int) -> tuple[int, int] | None:
        """``(squared distance, arc position)`` of the nearest outline point within ``reach``, or ``None``."""
        best: tuple[int, int] | None = None
        n = len(self.pts)
        for k in index.query(p[0] - reach, p[1] - reach, p[0] + reach, p[1] + reach):
            a, b = self.pts[k], self.pts[(k + 1) % n]
            foot = foot_on_segment(p, a, b)
            d2 = (p[0] - foot[0]) ** 2 + (p[1] - foot[1]) ** 2
            if d2 > reach * reach:
                continue
            pos = self.cum[k] + isqrt_round((foot[0] - a[0]) ** 2 + (foot[1] - a[1]) ** 2)
            if best is None or (d2, pos) < best:
                best = (d2, pos)
        return best


def _analyse(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> _Result:
    key = (static, placement, routing, intent, ctx)
    if _MEMO and all(a is b for a, b in zip(_MEMO[0][0], key, strict=True)):
        return _MEMO[0][1]
    result = _compute(static, placement, routing, intent, ctx)
    _MEMO[:] = [(key, result)]
    return result


def _compute(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> _Result:
    outer = ctx
    ctx = with_overrides(ctx, static, intent, PARAMS)
    l0 = max(courtyard_l0(static, placement.outline), 1)
    freq = ctx.limit_for("max_freq_mhz", PARAMS)
    pitch_lim = ctx.limit_for("pitch_mm", PARAMS)
    pitch = fence_pitch(float(freq.value), float(pitch_lim.value), float(ctx.param("er", PARAMS)))
    if pitch <= 0:
        outer.not_applicable("neither max_freq_mhz nor pitch_mm is given for the board")
        return _Result((), 0, l0)
    limit = pitch_lim if float(pitch_lim.value) > 0 else freq
    grounds = st.ground_nets(static, intent, ctx, RULE_ID)
    if not grounds:
        outer.not_applicable("no ground net on the board")
        return _Result((), 0, l0)
    cm = st.copper_model(static, placement, routing, ctx, rc.plane_nets(ctx, static) | frozenset(grounds))
    ring = Ring(placement.outline.outer)
    edge = _Edge(ring)
    if edge.total <= 0:
        outer.not_applicable("the board outline has no length")
        return _Result((), 0, l0)
    step = mm_to_nm(float(ctx.param("sample_mm", PARAMS)))
    band = mm_to_nm(float(ctx.param("band_mm", PARAMS)))
    grid = st.Grid(ring.bbox, step)
    step = grid.step
    inside = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
    holes = [Ring(h) for h in placement.outline.holes]
    st.paint(inside, st.rasterise(grid, ring))
    for h in holes:
        st.paint(inside, st.rasterise(grid, h), xor=True)
    n_edges = len(edge.pts)
    index = GridIndex()
    for k in range(n_edges):
        a, b = edge.pts[k], edge.pts[(k + 1) % n_edges]
        index.insert(
            k, min(a[0], b[0]) - band, min(a[1], b[1]) - band, max(a[0], b[0]) + band, max(a[1], b[1]) + band
        )
    # the sample offsets: a sample at arc length k * step, probed on the cells within the band
    n_samples = max(-(-edge.total // step), 1)
    gaps: list[_Gap] = []
    checked = 0
    unfilled: set[tuple[str, str]] = set()
    for net in grounds:
        fill: list[np.ndarray[Any, np.dtype[np.bool_]]] = []
        layers: list[int] = []
        for layer in range(len(cm.layers)):
            isl = [i for i in cm.net_islands(net) if i.layer == layer]
            has_zone = any(
                not z.teardrop and z.net == net and cm.layers[layer] in z.layers for z in cm.routing.zones
            )
            if not isl and not has_zone:
                continue
            if cm.ref_unknown(layer, (net,)):
                unfilled.add((net, cm.layers[layer]))
                continue
            if not isl:
                continue
            m = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
            for i in isl:
                st.paint(m, st.rasterise(grid, i.ring))
            fill.append(m & inside)
            layers.append(layer)
        if len(layers) < 2:
            continue
        stack = st.stack(fill)
        fenced = _fenced(grid, edge, stack, band, n_samples, step)
        if not any(fenced):
            continue
        positions = _fence_vias(cm, net, layers, edge, index, band)
        for lo, hi, full in _runs(fenced, n_samples):
            start, end = lo * step, hi * step
            spans = _gaps(positions, start, end, full, edge.total)
            checked += max(len(spans), 1)
            for pos, gap in spans:
                if gap > pitch:
                    gaps.append(_Gap(net, pos, gap, pitch, edge.at(pos + gap // 2), len(positions), limit))
    for net, layer in sorted(unfilled):
        outer.unknown(
            "EMC-EDGE-STITCH:ref_unknown",
            f"{layer}: the {net} pour is hatched or has no fill; ask the user to refill it in KiCad",
        )
    if checked == 0 and not unfilled:
        outer.not_applicable("no ground pour reaches the board edge on two copper layers")
    gaps.sort(key=lambda g: (g.net, g.start))
    return _Result(tuple(gaps), checked, l0)


def _fenced(
    grid: st.Grid,
    edge: _Edge,
    stack: np.ndarray[Any, np.dtype[np.bool_]],
    band: int,
    n_samples: int,
    step: int,
) -> list[bool]:
    """Per sample along the outline: ground fill within ``band`` inside the outline on two layers or more."""
    out: list[bool] = []
    band2 = band * band
    for k in range(n_samples):
        px, py = edge.at(k * step)
        c0, c1 = grid.cols(px - band, px + band)
        r0, r1 = grid.rows(py - band, py + band)
        if c0 > c1 or r0 > r1:
            out.append(False)
            continue
        xs = grid.ox + grid.half + np.arange(c0, c1 + 1, dtype=np.int64) * grid.step - px
        ys = grid.oy + grid.half + np.arange(r0, r1 + 1, dtype=np.int64) * grid.step - py
        disc = (ys[:, None] * ys[:, None] + xs[None, :] * xs[None, :]) <= band2
        sub = stack[:, r0 : r1 + 1, c0 : c1 + 1] & disc[None, :, :]
        out.append(int(sub.any(axis=(1, 2)).sum()) >= 2)
    return out


def _runs(fenced: list[bool], n: int) -> list[tuple[int, int, bool]]:
    """Maximal runs of fenced samples as ``(first, last, whole loop)``; a run may wrap past the last sample
    (then ``last`` is at or above ``n``)."""
    if all(fenced):
        return [(0, n, True)]
    shift = fenced.index(False)
    runs: list[tuple[int, int, bool]] = []
    k = 0
    while k < n:
        if not fenced[(shift + k) % n]:
            k += 1
            continue
        j = k
        while j + 1 < n and fenced[(shift + j + 1) % n]:
            j += 1
        first = (shift + k) % n
        runs.append((first, first + (j - k), False))
        k = j + 1
    return runs


def _fence_vias(
    cm: CopperModel, net: str, fill_layers: list[int], edge: _Edge, index: GridIndex, band: int
) -> list[int]:
    """Sorted arc positions of the vias of the net near the outline that join two layers carrying its pour."""
    have = set(fill_layers)
    out: list[int] = []
    for vi in cm.net_vias(net):
        via = cm.routing.vias[vi]
        if len(have.intersection(cm.via_span(via))) < 2:
            continue
        reach = band + via.size // 2
        hit = edge.project(index, (int(via.at[0]), int(via.at[1])), reach)
        if hit is not None:
            out.append(hit[1])
    return sorted(out)


def _gaps(positions: list[int], start: int, end: int, full: bool, total: int) -> list[tuple[int, int]]:
    """``(start arc position, length)`` of the stretches of the run without a via between consecutive ones."""
    if full:
        if not positions:
            return [(0, total)]
        pts = [*positions, positions[0] + total]
        return [(pts[k] % total, pts[k + 1] - pts[k]) for k in range(len(pts) - 1)]
    inside = [q for p in positions for q in (p, p + total) if start <= q <= end]
    pts = [start, *sorted(inside), end]
    return [(pts[k] % total, pts[k + 1] - pts[k]) for k in range(len(pts) - 1)]


class EmcEdgeStitch(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"vias", "zones"})
    invariants = frozenset({"translation", "rename", "local"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        res = _analyse(static, placement, routing, intent, ctx)
        out = [
            Violation(
                RULE_ID,
                (),
                (),
                f"{g.net}|{g.start}",
                g.gap,
                g.pitch,
                "mm",
                g.at,
                cost=(g.gap - g.pitch) / res.l0,
                nets=(g.net,),
                extra={"net": g.net, "pitch_mm": nm_to_mm(g.pitch), "vias": g.vias},
                limit_ref=g.limit,
            )
            for g in res.gaps
        ]
        out.sort(key=lambda v: (v.discriminator, v.ids))
        return out

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances: the spans between fence vias along the fenced edge runs (per ground net); fired: spans
        over the pitch."""
        return _analyse(static, placement, routing, intent, ctx).checked, len(violations)

    def hint(self, v: Violation) -> str:
        x = v.extra
        return (
            f"{fmt_mm(v.measured)} mm of the board edge near "
            f"({nm_to_mm(v.at[0]):.2f}, {nm_to_mm(v.at[1]):.2f}) has {x['net']} pours on two layers "
            f"but no {x['net']} via (fence pitch {fmt_mm(v.limit or 0)} mm); "
            f"add {x['net']} vias along the edge, inside the band the pour reaches."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [
            FixAction(
                "add_via",
                {"net": str(v.extra["net"]), "x_mm": nm_to_mm(v.at[0]), "y_mm": nm_to_mm(v.at[1])},
            )
        ]


REGISTRY.register(EmcEdgeStitch())
