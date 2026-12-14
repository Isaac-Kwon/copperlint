"""PLANE-FRAG: a ground plane that is split into pieces or cut by traces of other nets.

A layer is a plane of a ground net G when G's plane copper covers at least ``min_plane_share`` of the board
outline (the share RET-PATH uses for a reference plane). Ground nets are those the facts call ground plus
the nets of an approved ``ground_domains`` entry. Two defects are reported per plane layer:

``split``: G's fill on the layer falls into more than one piece of at least ``min_island_mm2``. The pieces
are sorted by area (largest first, then by zone); one finding per piece after the largest, "piece 2 of 3".

``cut``: tracks and arcs of another net on an inner plane layer (outer layers only with
``judge_outer_cuts``: an outer pour shares its layer with routing). Their length inside G's zone outline on
that layer is summed per run of touching pieces of one net, and a run longer than ``max_cut_mm`` is one
finding.
Fix: move the track to a signal layer.

A layer where G's zone is hatched or has no fill gives an unknown (ask the user to refill it), never a
finding and never clean. Zones are never refilled. Placement moves do not move copper, so ``delta_cost`` is
zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Final

from copperlint.copper import CopperModel, IslandRef, Ring, capsules_overlap, segment_polygon_intervals
from copperlint.copper.kernels import Pt, idist
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm2_to_mm2, nm_to_mm
from copperlint.rules.base import FixAction, KeyKind, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _plane_common as pc
from copperlint.rules.builtin._mixed import net_domains, quiet
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._soft_common import courtyard_l0
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "PLANE-FRAG"
_KEYS: frozenset[KeyKind] = frozenset({"net"})

PARAMS: Mapping[str, Param] = {
    "min_plane_share": Param(
        0.5,
        "ratio",
        "provisional default, as RET-PATH: a layer is a plane of a net only if its plane pours cover at "
        "least this share of the board outline area",
        minimum=0.0,
        keys=_KEYS,
        stricter="higher",
    ),
    "min_island_mm2": Param(
        4.0,
        "mm2",
        "(heuristic) a piece of plane smaller than this is a fragment left by clearances, not a split plane",
        minimum=0.0,
        keys=_KEYS,
        stricter="higher",
    ),
    "max_cut_mm": Param(
        5.0,
        "mm",
        "(heuristic) most length of another net's track that may run through a ground plane on its own "
        "layer; a short crossing at a pad escape is normal, a long run cuts the return path",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "judge_outer_cuts": Param(
        False,
        "none",
        "(heuristic) an outer-layer pour on a board shares the layer with part escapes and routing, so long "
        "tracks through it are normal; only inner planes are dedicated references",
        keys=_KEYS,
    ),
}


@dataclass(frozen=True, slots=True)
class _Split:
    net: str
    layer: int
    isl: IslandRef
    rank: int
    count: int
    limit: Limit


@dataclass(frozen=True, slots=True)
class _Cut:
    net: str
    layer: int
    other: str
    length: int
    at: Pt
    pieces: tuple[str, ...]
    limit: Limit


@dataclass(frozen=True, slots=True)
class _Analysis:
    splits: tuple[_Split, ...]
    cuts: tuple[_Cut, ...]
    judged: int


@dataclass(frozen=True, slots=True)
class _Piece:
    id: str
    net: str
    segs: tuple[tuple[Pt, Pt], ...]
    width: int


def _ground_nets(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[str]:
    return sorted(net_domains(static, intent, quiet(ctx)).ground)


def _pieces(cm: CopperModel, layer: int, skip: str) -> list[_Piece]:
    """Tracks and arcs on ``layer`` whose net is not ``skip``, as straight segments."""
    out: list[_Piece] = []
    for ti, t in enumerate(cm.routing.tracks):
        if cm.layer_of(t.layer) == layer and t.net != skip:
            out.append(_Piece(cm.track_id(ti), t.net or "", ((t.start, t.end),), t.width))
    for ai, arc in enumerate(cm.routing.arcs):
        if cm.layer_of(arc.layer) == layer and arc.net != skip:
            pts = cm.arc_points(ai)
            segs = tuple((pts[k], pts[k + 1]) for k in range(len(pts) - 1))
            out.append(_Piece(cm.arc_id(ai), arc.net or "", segs, arc.width))
    return sorted(out, key=lambda p: p.id)


def _inside(piece: _Piece, rings: Sequence[Ring]) -> tuple[Fraction, Pt | None]:
    """Length of the piece inside the union of ``rings`` (exact), and a point in its longest stretch."""
    total = Fraction(0)
    best: tuple[Fraction, Pt] | None = None
    for a, b in piece.segs:
        spans: list[tuple[Fraction, Fraction]] = []
        for r in rings:
            spans.extend(segment_polygon_intervals(a, b, r))
        spans.sort()
        merged: list[tuple[Fraction, Fraction]] = []
        for s0, s1 in spans:
            if merged and s0 <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], s1))
            else:
                merged.append((s0, s1))
        seg_len = idist(a, b)
        for s0, s1 in merged:
            ln = (s1 - s0) * seg_len
            total += ln
            if best is None or ln > best[0]:
                mid = (s0 + s1) / 2
                best = (ln, (a[0] + round((b[0] - a[0]) * mid), a[1] + round((b[1] - a[1]) * mid)))
    return total, (best[1] if best else None)


def _runs(pieces: Sequence[_Piece]) -> list[list[_Piece]]:
    """Groups of pieces of one net whose copper touches."""
    parent = list(range(len(pieces)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, p in enumerate(pieces):
        for j in range(i + 1, len(pieces)):
            q = pieces[j]
            if p.net != q.net or find(i) == find(j):
                continue
            if any(capsules_overlap(a, b, p.width, c, d, q.width) for a, b in p.segs for c, d in q.segs):
                parent[max(find(i), find(j))] = min(find(i), find(j))
    groups: dict[int, list[_Piece]] = {}
    for i, p in enumerate(pieces):
        groups.setdefault(find(i), []).append(p)
    return [groups[k] for k in sorted(groups)]


def _analyse(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> _Analysis | None:
    outer = ctx
    ctx = with_overrides(ctx, static, intent, PARAMS)
    cm = pc.model_of(ctx, static, placement, routing)
    ground = [
        n
        for n in _ground_nets(static, intent, ctx)
        if any(z.net == n and not z.teardrop for z in routing.zones)
    ]
    if not ground:
        outer.not_applicable("no ground net with a copper zone")
        return None
    splits: list[_Split] = []
    cuts: list[_Cut] = []
    judged = 0
    unknown: set[int] = set()
    for net in ground:
        keys = [net_key(net)]
        share_ref = ctx.limit_for("min_plane_share", PARAMS, keys)
        island_ref = ctx.limit_for("min_island_mm2", PARAMS, keys)
        cut_ref = ctx.limit_for("max_cut_mm", PARAMS, keys)
        share = Fraction(str(float(share_ref.value)))
        min_island = pc.mm2_to_nm2(float(island_ref.value))
        max_cut = mm_to_nm(float(cut_ref.value))
        outer_ref = ctx.limit_for("judge_outer_cuts", PARAMS, keys)
        outer_cuts = bool(outer_ref.value)
        for layer, name in enumerate(cm.layers):
            zones = [z for z in routing.zones if z.net == net and not z.teardrop and name in z.layers]
            if not zones:
                continue
            if cm.ref_unknown(layer, [net]):
                unknown.add(layer)
                continue
            if cm.plane_coverage(layer, [net]) < share:
                continue
            judged += 1
            big = [i for i in cm.plane_islands(layer, [net]) if pc.area_nm2(i) >= min_island]
            big.sort(key=lambda i: (-i.area2, pc.island_key(cm, i)))
            splits.extend(
                _Split(net, layer, isl, k + 1, len(big), island_ref) for k, isl in enumerate(big) if k
            )
            if not outer_cuts and layer in (0, len(cm.layers) - 1):
                continue
            rings = [Ring(z.outline) for z in zones]
            hits: list[tuple[_Piece, Fraction, Pt]] = []
            for p in _pieces(cm, layer, net):
                ln, at = _inside(p, rings)
                if ln > 0 and at is not None:
                    hits.append((p, ln, at))
            by_id = {p.id: (ln, at) for p, ln, at in hits}
            for run in _runs([p for p, _, _ in hits]):
                total = round(sum(by_id[p.id][0] for p in run))
                if total <= max_cut:
                    continue
                top = max(run, key=lambda p: (by_id[p.id][0], p.id))
                cuts.append(
                    _Cut(net, layer, run[0].net, total, by_id[top.id][1], tuple(p.id for p in run), cut_ref)
                )
    for layer in sorted(unknown):
        outer.unknown(
            "PLANE-FRAG:ref_unknown",
            f"{cm.layers[layer]}: ground plane zone is hatched or has no fill; ask the user to refill it "
            "in KiCad",
        )
    return _Analysis(tuple(splits), tuple(cuts), judged)


class PlaneFrag(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks", "zones"})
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
        if res is None:
            return []
        cm = pc.model_of(ctx, static, placement, routing)
        l0 = max(courtyard_l0(static, placement.outline), 1)
        out: list[Violation] = []
        for s in res.splits:
            area = pc.area_nm2(s.isl)
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    f"split|{s.net}|{cm.layers[s.layer]}|{pc.island_key(cm, s.isl)}",
                    area,
                    pc.mm2_to_nm2(float(s.limit.value)),
                    "mm2",
                    pc.corner(s.isl),
                    cost=area / (l0 * l0),
                    side=pc.side_of(cm, s.layer),  # type: ignore[arg-type]
                    nets=(s.net,),
                    limit_ref=s.limit,
                    extra={
                        "kind": "split",
                        "net": s.net,
                        "layer": cm.layers[s.layer],
                        "piece": s.rank,
                        "pieces": s.count,
                    },
                )
            )
        for c in res.cuts:
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    f"cut|{c.net}|{cm.layers[c.layer]}|{c.other}|{c.pieces[0]}",
                    c.length,
                    mm_to_nm(float(c.limit.value)),
                    "mm",
                    c.at,
                    cost=c.length / l0,
                    side=pc.side_of(cm, c.layer),  # type: ignore[arg-type]
                    nets=tuple(dict.fromkeys((c.net, c.other))) if c.other else (c.net,),
                    limit_ref=c.limit,
                    extra={
                        "kind": "cut",
                        "net": c.net,
                        "layer": cm.layers[c.layer],
                        "other": c.other,
                        "item": c.pieces[0],
                    },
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
        """Instances: ground plane layers judged; fired: layers with a split or a cut."""
        res = _analyse(static, placement, routing, intent, ctx)
        if res is None:
            return 0, 0
        fired = {(s.net, s.layer) for s in res.splits} | {(c.net, c.layer) for c in res.cuts}
        return res.judged, len(fired)

    def hint(self, v: Violation) -> str:
        x = v.extra
        if x["kind"] == "split":
            return (
                f"{x['net']} plane on {x['layer']} split: piece {x['piece']} of {x['pieces']}, "
                f"{nm2_to_mm2(v.measured):.1f} mm2; join the pieces with a wider neck or stitching vias, or "
                "remove what cuts the plane."
            )
        other = x["other"] or "an unnamed net"
        return (
            f"{other} runs {nm_to_mm(v.measured):.2f} mm through the {x['net']} plane on {x['layer']} "
            f"(limit {nm_to_mm(v.limit or 0):.2f} mm): move the track to a signal layer."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if v.extra.get("kind") == "cut":
            return [FixAction("reroute_hint", {"net": str(v.extra["other"]), "uuid": str(v.extra["item"])})]
        return []


REGISTRY.register(PlaneFrag())
