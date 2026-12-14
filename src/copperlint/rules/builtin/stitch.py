"""STITCH: ground pours on two copper layers are tied together by vias often enough.

Two ground pours that face each other across the board are only one ground at high frequency when vias (or
plated through-hole pins) of the ground net join them close to every point where they overlap; between the
vias the two pours act as a cavity and resonate. For each ground net and each pair of copper layers that
both carry a pour island of it, and for each two islands whose boxes overlap, the rule samples a grid of
``sample_mm`` (anchored at the minimum corner of the board outline box, one sample per cell centre) and
keeps the samples that lie inside both islands, inside the outline (not in a cut-out) and at least
``edge_margin_mm`` from the board edge. A pair is judged only when the kept samples cover
``min_overlap_mm2`` or more. The connectors are the vias of the net that span both layers and its plated
through-hole pins; the reach of a sample is its distance to the nearest connector.

* ``gap``: the largest reach is above ``pitch_mm / sqrt(2)``, the farthest any point lies from the nearest via
  of a square grid of that pitch. One finding per net, layer pair and island pair: the farthest sample is the
  position, the reach the measure, ``uncovered_mm2`` the area of the samples beyond the limit;
* ``none``: no via or pin of the net joins the two layers at all (the reach is not defined; the finding
reports   twice the limit).

The test is made on squared integers (``2 * reach^2 > pitch^2``). A layer whose pour of the net is hatched or
holds no fill is not judged and is reported as unknown (ask the user to refill it); the rule never refills.
The cost is the uncovered area over the square of the board's part size constant.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from math import isqrt
from typing import Any

import numpy as np

from copperlint.copper import CopperModel
from copperlint.copper.kernels import Ring
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    FixAction,
    InstanceKey,
    KeyKind,
    Limit,
    Param,
    Priority,
    RuleContext,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin import _stitch as st
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._soft_common import courtyard_l0
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "STITCH"
_KEYS: frozenset[KeyKind] = frozenset({"net"})

PARAMS: Mapping[str, Param] = {
    "pitch_mm": Param(
        10.0,
        "mm",
        "(heuristic) stitching via pitch of a square grid; a point of the overlap is judged against "
        "pitch / sqrt(2), the farthest any point lies from the nearest via of such a grid; no standard "
        "fixes the pitch (lambda / 20 of the highest frequency of concern is the usual rule of thumb, "
        "see EMC-EDGE-STITCH)",
        minimum=0.1,
        keys=_KEYS,
        stricter="lower",
    ),
    "sample_mm": Param(
        0.5,
        "mm",
        "(heuristic) sampling grid of the overlap; finer than 0.1 mm is raised to what a board can afford",
        minimum=0.1,
    ),
    "edge_margin_mm": Param(
        1.0,
        "mm",
        "(heuristic) samples closer than this to the board edge or a cut-out are not judged; a pour is "
        "pulled back from the edge by the fab rule anyway",
        minimum=0.0,
    ),
    "min_overlap_mm2": Param(
        25.0,
        "mm2",
        "(heuristic) pour islands that face each other over less than this area are not judged; a small "
        "overlap carries no cavity of interest",
        minimum=0.0,
    ),
}


@dataclass(frozen=True, slots=True)
class _Finding:
    net: str
    layers: tuple[str, ...]
    """Copper layers in stack order that the finding concerns."""
    pairs: tuple[tuple[str, str], ...]
    islands: tuple[str, str]
    problem: str
    reach: int
    limit: int
    pitch: int
    at: tuple[int, int]
    cells: int
    step: int
    connectors: int
    pitch_limit: Limit


@dataclass(frozen=True, slots=True)
class _Result:
    findings: tuple[_Finding, ...]
    checked: int
    l0: int


_MEMO: list[tuple[tuple[object, ...], _Result]] = []


def _analyse(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> _Result:
    """The result is kept for the last call (``violations`` and ``instance_counts`` ask for the same run)."""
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
    grounds = st.ground_nets(static, intent, ctx, RULE_ID)
    if not grounds:
        outer.not_applicable("no ground net on the board")
        return _Result((), 0, l0)
    cm = st.copper_model(static, placement, routing, ctx, rc.plane_nets(ctx, static) | frozenset(grounds))
    ring = Ring(placement.outline.outer)
    step = mm_to_nm(float(ctx.param("sample_mm", PARAMS)))
    margin = mm_to_nm(float(ctx.param("edge_margin_mm", PARAMS)))
    min_area = mm_to_nm(float(ctx.param("min_overlap_mm2", PARAMS))) * 1_000_000  # mm2 -> nm2
    grid = st.Grid(ring.bbox, step)
    step = grid.step
    rasters: dict[str, st.Win | None] = {}
    board: np.ndarray[Any, np.dtype[np.bool_]] | None = None
    findings: list[_Finding] = []
    checked = 0
    unfilled: set[tuple[str, str]] = set()
    judged_any = False
    for net in grounds:
        layers: dict[int, list[Any]] = {}
        for layer in range(len(cm.layers)):
            isl = [i for i in cm.net_islands(net) if i.layer == layer]
            if not isl and not _has_zone(cm, net, layer):
                continue
            if cm.ref_unknown(layer, (net,)):
                unfilled.add((net, cm.layers[layer]))
                continue
            if isl:
                # largest first, ties by position: names do not depend on the order of the zones in the file
                layers[layer] = sorted(isl, key=lambda x: (-x.area2, x.ring.bbox, x.id))
        if len(layers) < 2:
            continue
        keys: list[InstanceKey] = [net_key(net)]
        pitch_lim = ctx.limit_for("pitch_mm", PARAMS, keys)
        pitch = mm_to_nm(float(pitch_lim.value))
        limit = isqrt(pitch * pitch // 2)
        coverage: dict[tuple[tuple[int, int], ...], np.ndarray[Any, np.dtype[np.bool_]]] = {}
        names = sorted(layers)
        for ai, a in enumerate(names):
            for b in names[ai + 1 :]:
                conns = _connectors(cm, net, a, b)
                for ki, i in enumerate(layers[a]):
                    for kj, j in enumerate(layers[b]):
                        ib, jb = i.ring.bbox, j.ring.bbox
                        if ib[2] < jb[0] or jb[2] < ib[0] or ib[3] < jb[1] or jb[3] < ib[1]:
                            continue
                        wi = _raster(grid, rasters, i.id, i.ring)
                        wj = _raster(grid, rasters, j.id, j.ring)
                        if wi is None or wj is None:
                            continue
                        win = st.overlap(wi, wj)
                        if win is None:
                            continue
                        if board is None:
                            board = _board_mask(grid, placement, margin)
                        win = st.Win(win.x0, win.y0, win.m & board[win.y0 : win.y1, win.x0 : win.x1])
                        cells = int(win.m.sum())
                        if cells * step * step < min_area or cells == 0:
                            continue
                        judged_any = True
                        checked += 1
                        f = _judge(grid, win, conns, coverage, pitch, limit, cells)
                        if f is not None:
                            reach, at, bad, problem = f
                            findings.append(
                                _Finding(
                                    net,
                                    (cm.layers[a], cm.layers[b]),
                                    ((cm.layers[a], cm.layers[b]),),
                                    (f"{cm.layers[a]}#{ki}", f"{cm.layers[b]}#{kj}"),
                                    problem,
                                    reach,
                                    limit,
                                    pitch,
                                    at,
                                    bad,
                                    step,
                                    len(conns),
                                    pitch_lim,
                                )
                            )
    for net, layer in sorted(unfilled):
        outer.unknown(
            "STITCH:ref_unknown",
            f"{layer}: the {net} pour is hatched or has no fill; ask the user to refill it in KiCad",
        )
    if not judged_any and not unfilled:
        outer.not_applicable("no ground pours on two copper layers overlap by min_overlap_mm2")
    merged = _merge(findings, cm.layers)
    merged.sort(key=_disc)
    return _Result(tuple(merged), checked, l0)


def _has_zone(cm: CopperModel, net: str, layer: int) -> bool:
    name = cm.layers[layer]
    return any(not z.teardrop and z.net == net and name in z.layers for z in cm.routing.zones)


def _merge(found: list[_Finding], stack: Sequence[str]) -> list[_Finding]:
    """One finding per net, problem and worst point: a via that joins every layer leaves the same defect on
    every layer pair, so the pairs are listed in one finding (largest reach and area, first pair names it)."""
    order = {name: k for k, name in enumerate(stack)}
    groups: dict[tuple[str, str, tuple[int, int]], list[_Finding]] = {}
    for f in found:
        groups.setdefault((f.net, f.problem, f.at), []).append(f)
    out: list[_Finding] = []
    for group in groups.values():
        first = group[0]
        pairs = tuple(sorted({p for f in group for p in f.pairs}, key=lambda p: (order[p[0]], order[p[1]])))
        names = sorted({n for p in pairs for n in p}, key=lambda n: order[n])
        out.append(
            replace(
                first,
                layers=tuple(names),
                pairs=pairs,
                reach=max(f.reach for f in group),
                cells=max(f.cells for f in group),
                connectors=max(f.connectors for f in group),
            )
        )
    return out


def _disc(f: _Finding) -> str:
    return f"{f.net}|{f.problem}|{f.pairs[0][0]}|{f.pairs[0][1]}|{f.islands[0]}|{f.islands[1]}"


def _raster(grid: st.Grid, cache: dict[str, st.Win | None], key: str, ring: Ring) -> st.Win | None:
    if key not in cache:
        cache[key] = st.rasterise(grid, ring)
    return cache[key]


def _board_mask(grid: st.Grid, placement: Placement, margin: int) -> np.ndarray[Any, np.dtype[np.bool_]]:
    """Cells inside the outline, outside its cut-outs and at least ``margin`` from every outline edge."""
    ol = placement.outline
    rings = [Ring(ol.outer), *(Ring(h) for h in ol.holes)]
    mask = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
    st.paint(mask, st.rasterise(grid, rings[0]))
    for hole in rings[1:]:
        st.paint(mask, st.rasterise(grid, hole), xor=True)
    mask &= ~st.near_edges(grid, rings, margin)
    return mask


def _connectors(cm: CopperModel, net: str, a: int, b: int) -> list[tuple[int, int]]:
    """Centres of the vias of the net that span both layers and of its through-hole pins on both."""
    out: set[tuple[int, int]] = set()
    for vi in cm.net_vias(net):
        via = cm.routing.vias[vi]
        span = cm.via_span(via)
        if a in span and b in span:
            out.add((int(via.at[0]), int(via.at[1])))
    for ref in cm.net_pads(net):
        pc = cm.pad(ref)
        if pc.kind is PadKind.THT and a in pc.layers and b in pc.layers:
            out.add((int(pc.center[0]), int(pc.center[1])))
    return sorted(out)


def _coverage(
    grid: st.Grid,
    conns: list[tuple[int, int]],
    cache: dict[tuple[tuple[int, int], ...], np.ndarray[Any, np.dtype[np.bool_]]],
    pitch: int,
) -> np.ndarray[Any, np.dtype[np.bool_]]:
    """Cells whose centre lies within ``pitch / sqrt(2)`` of a connector (``2 * d^2 <= pitch^2``)."""
    key = tuple(conns)
    hit = cache.get(key)
    if hit is not None:
        return hit
    cov = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
    reach = isqrt(pitch * pitch // 2) + 1
    p2 = pitch * pitch
    for x, y in conns:
        c0, c1 = grid.cols(x - reach, x + reach)
        r0, r1 = grid.rows(y - reach, y + reach)
        if c0 > c1 or r0 > r1:
            continue
        xs = grid.ox + grid.half + np.arange(c0, c1 + 1, dtype=np.int64) * grid.step - x
        ys = grid.oy + grid.half + np.arange(r0, r1 + 1, dtype=np.int64) * grid.step - y
        d2 = ys[:, None] * ys[:, None] + xs[None, :] * xs[None, :]
        cov[r0 : r1 + 1, c0 : c1 + 1] |= 2 * d2 <= p2
    cache[key] = cov
    return cov


def _judge(
    grid: st.Grid,
    win: st.Win,
    conns: list[tuple[int, int]],
    cache: dict[tuple[tuple[int, int], ...], np.ndarray[Any, np.dtype[np.bool_]]],
    pitch: int,
    limit: int,
    cells: int,
) -> tuple[int, tuple[int, int], int, str] | None:
    """``(reach nm, farthest point, samples beyond the limit, problem)``, or ``None`` when all is tied."""
    if not conns:
        iy, ix = (int(v) for v in st.argwhere(win.m)[0])
        return 2 * limit, (grid.cx(win.x0 + ix), grid.cy(win.y0 + iy)), cells, "none"
    cov = _coverage(grid, conns, cache, pitch)
    bad = win.m & ~cov[win.y0 : win.y1, win.x0 : win.x1]
    where = st.argwhere(bad)
    if where.shape[0] == 0:
        return None
    xs, ys = grid.centres(win)
    pts = st.stack((xs[where[:, 1]], ys[where[:, 0]]), axis=1)
    d2 = st.reach_d2(pts, np.asarray(conns, dtype=np.int64))
    worst = st.argmax(d2)
    return isqrt(int(d2[worst])), (int(pts[worst, 0]), int(pts[worst, 1])), int(where.shape[0]), "gap"


class Stitch(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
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
        out: list[Violation] = []
        for f in res.findings:
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    _disc(f),
                    f.reach,
                    f.limit,
                    "mm",
                    f.at,
                    cost=float(Fraction(f.cells * f.step * f.step, res.l0 * res.l0)),
                    nets=(f.net,),
                    extra={
                        "net": f.net,
                        "problem": f.problem,
                        "layers": ", ".join(f.layers),
                        "layer_pairs": [f"{a}-{b}" for a, b in f.pairs],
                        "uncovered_mm2": f.cells * f.step * f.step / 1e12,
                        "connectors": f.connectors,
                        "pitch_mm": nm_to_mm(f.pitch),
                    },
                    limit_ref=f.pitch_limit,
                )
            )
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
        """Instances: judged pour overlaps (net, layer pair, island pair); fired: those with a finding."""
        return _analyse(static, placement, routing, intent, ctx).checked, len(violations)

    def hint(self, v: Violation) -> str:
        x = v.extra
        where = f"({nm_to_mm(v.at[0]):.2f}, {nm_to_mm(v.at[1]):.2f})"
        if x["problem"] == "none":
            return (
                f"the {x['net']} pours on {x['layers']} are not joined by any via or through-hole pin; "
                f"add {x['net']} vias, one per {x['pitch_mm']:.1f} mm, e.g. near {where}."
            )
        return (
            f"the {x['net']} pours on {x['layers']} are {fmt_mm(v.measured)} mm from the nearest "
            f"joining via at "
            f"{where} (limit {fmt_mm(v.limit or 0)} mm for a {x['pitch_mm']:.1f} mm pitch), "
            f"{x['uncovered_mm2']:.1f} mm2 beyond it; add a {x['net']} via near {where}."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [
            FixAction(
                "add_via",
                {"net": str(v.extra["net"]), "x_mm": nm_to_mm(v.at[0]), "y_mm": nm_to_mm(v.at[1])},
            )
        ]


REGISTRY.register(Stitch())
