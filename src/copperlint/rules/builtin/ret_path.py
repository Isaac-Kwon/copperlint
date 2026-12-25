"""RET-PATH: a fast signal runs over a hole, split or slot in its reference plane.

Scope nets are the nets of an approved intent net class of kind ``high_speed``, ``clock`` or ``sensitive``,
every differential pair candidate and the crystal nets from the facts (the nets of a crystal's pads that
reach another pad, ground excluded, and its clock pins), plus nets an approved ``net_signals`` record gives
an edge of at most ``scope_max_rise_ps``; plane nets are never in scope. Unlike RET-VIA, no net is picked by
its name and analog nets are not left out. A track piece on layer L is judged
against the adjacent copper layers that qualify as a reference (plane copper over at least a share of the
board, a known fill). A point counts as referenced when any qualifying adjacent layer has plane copper under
it. Uncovered stretches ("void runs") are joined along a track path, classified by the plane copper at their
two ends and measured on the track centreline:

* ``split``: the ends lie on plane copper of different nets (return current must change nets);
* ``slot``: different islands of the same net (the return detours through vias or other layers);
* ``void``: the same island (a hole: antipads, cut-outs) or the run reaches the end of the track path.

``split`` and ``slot`` count at any length; ``void`` counts from ``min_void_run_mm``. The part of a run within
``escape_mm`` of the net's own pads or vias is not counted (antipads and fan-out gaps are normal there).

Placement moves do not move copper: ``delta_cost`` returns zero and the placer holds this rule at its start
value. Zones are never refilled; hatched or unfilled plane zones make that layer unknown, not clean.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Final

from copperlint.copper import CopperModel
from copperlint.copper.kernels import Pt, idist, segment_polygon_intervals
from copperlint.copper.values import CoverInterval, PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    FixAction,
    Limit,
    Param,
    Priority,
    RuleContext,
    Tier,
    Violation,
)
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._signal import SCOPE_MAX_RISE_PARAM, record_scope
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "RET-PATH"
SCOPE_KINDS: Final = frozenset({"high_speed", "clock", "sensitive"})

PARAMS: Mapping[str, Param] = {
    "min_ref_coverage": Param(
        0.5,
        "ratio",
        "provisional default: a layer is a reference only if its plane pours cover at least this share of "
        "the board outline area",
        minimum=0.0,
        keys=frozenset({"net"}),
        stricter="higher",
    ),
    "min_void_run_mm": Param(
        1.5,
        "mm",
        "85th percentile of 112 void runs under scope nets on 15 public boards, 1.57 mm (the first "
        "provisional default was 1.0 mm, which fired on 31 of them)",
        minimum=0.001,
    ),
    "escape_mm": Param(
        0.5,
        "mm",
        "provisional default: clearance added to a pad half-size or via radius; a void inside it is a "
        "fan-out gap and is not counted",
        minimum=0.0,
    ),
    "scope": Param(
        "classified",
        "text",
        "provisional default: classified = nets of an approved class of kind high_speed, clock or "
        "sensitive, every differential pair candidate and the crystal nets (crystal pads and clock pins); "
        "no net is picked by its name (unlike RET-VIA); all_signals adds every signal net",
        choices=("classified", "all_signals"),
    ),
    "scope_max_rise_ps": SCOPE_MAX_RISE_PARAM,
}


# --------------------------------------------------------------------------- scope


def _plane_nets(ctx: RuleContext, static: BoardStatic) -> frozenset[str]:
    nets = ctx.facts.get("nets")
    if isinstance(nets, list) and nets:
        return frozenset(str(n["name"]) for n in nets if n.get("plane_net"))  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType, reportUnknownMemberType]
    return frozenset(n.name for n in static.nets if n.plane_net)


def _scope_nets(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, plane: frozenset[str], mode: str
) -> list[str]:
    """Sorted names of the nets to judge."""
    facts = ctx.facts
    known = {n.name for n in static.nets}
    kinds: dict[str, str] = {}
    for n in facts.get("nets") or ():
        kinds[str(n["name"])] = str(n.get("kind", ""))
    found: set[str] = set()
    for pair in facts.get("diff_pair_candidates") or ():
        found.update(str(pair[k]) for k in ("p", "n") if str(pair.get(k, "")) in known)
    pad_count: dict[str, int] = defaultdict(int)
    for fp in static.footprints:
        for pad in fp.pads:
            if pad.net is not None:
                pad_count[pad.net] += 1
    for cr in facts.get("crystals") or ():
        row = static.index.get(str(as_map(cr.get("component")).get("id", "")))
        if row is None:
            continue
        for pad in static.footprints[row].pads:
            net = pad.net
            if net is not None and kinds.get(net) != "ground" and pad_count[net] >= 2:
                found.add(net)
        for pin in cr.get("clock_pins") or ():
            prow = static.index.get(str(pin.get("id", "")))
            if prow is None:
                continue
            for pad in static.footprints[prow].pads:
                if pad.number == str(pin.get("pad", "")) and pad.net is not None:
                    found.add(pad.net)
    for entry in approved(intent, "net_classes"):
        if entry.get("kind") not in SCOPE_KINDS:
            continue
        for name in entry.get("nets") or ():
            if str(name) in known:
                found.add(str(name))
            else:
                ctx.unknown("other", f"net class {entry.get('id', '')}: net {name} is not on the board")
    if mode == "all_signals":
        found.update(n for n, k in kinds.items() if k == "signal")
    found |= record_scope(static, intent, ctx, float(ctx.param("scope_max_rise_ps", PARAMS)))
    return sorted(n for n in found if n not in plane)


def _scope(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[str]:
    """Sorted names of the nets the rule judges (``ctx`` with the overrides applied). The one definition: the
    rule's run and the router's prices both read it."""
    return _scope_nets(static, intent, ctx, _plane_nets(ctx, static), str(ctx.param("scope", PARAMS)))


def judged_nets(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[str]:
    """The nets this rule judges, as its own run picks them: the router prices only these."""
    return _scope(static, intent, ctx)


# --------------------------------------------------------------------------- chains


@dataclass(frozen=True, slots=True)
class _Piece:
    item: str
    a: Pt
    b: Pt
    length: int


@dataclass(frozen=True, slots=True)
class _Cover:
    s0: Fraction
    s1: Fraction
    layer: int
    island: str
    net: str | None


@dataclass(frozen=True, slots=True)
class _Run:
    kind: str
    s0: Fraction
    s1: Fraction
    length: int
    """Counted length in nm: the run minus the parts inside the escape distance of own pads and vias."""
    net_a: str | None
    net_b: str | None
    ref_layer: int
    ordinal: int
    """Position of the run among those that start in the same piece."""
    piece: int
    """Index of the piece the run starts in."""
    mid: Pt


@dataclass(frozen=True, slots=True)
class _Chain:
    net: str
    layer: int
    pieces: tuple[_Piece, ...]
    runs: tuple[_Run, ...]
    ends: tuple[Pt, Pt]

    @property
    def key(self) -> str:
        return f"{self.net}|{self.layer}|{self.pieces[0].item}"


@dataclass(frozen=True, slots=True)
class _Analysis:
    chains: tuple[_Chain, ...]
    judged: int
    """Chains that had a qualifying reference layer."""
    coverage: Mapping[str, Limit] = field(default_factory=lambda: {})
    """Where each scope net's reference-coverage threshold came from."""
    void_ref: Limit | None = None
    """Where ``min_void_run_mm`` came from."""


def _net_pieces(cm: CopperModel, net: str) -> dict[int, list[_Piece]]:
    """Straight pieces of the net's tracks and flattened arcs by copper layer index, in file order."""
    out: dict[int, list[_Piece]] = defaultdict(list)
    for ti in cm.net_tracks(net):
        t = cm.routing.tracks[ti]
        layer = cm.layer_of(t.layer)
        if layer is None or t.start == t.end:
            continue
        out[layer].append(_Piece(cm.track_id(ti), t.start, t.end, idist(t.start, t.end)))
    for ai in cm.net_arcs(net):
        arc = cm.routing.arcs[ai]
        layer = cm.layer_of(arc.layer)
        if layer is None:
            continue
        pts = cm.arc_points(ai)
        for k in range(len(pts) - 1):
            if pts[k] != pts[k + 1]:
                out[layer].append(
                    _Piece(f"{cm.arc_id(ai)}#{k}", pts[k], pts[k + 1], idist(pts[k], pts[k + 1]))
                )
    return out


def _terminals(cm: CopperModel, net: str, layer: int) -> tuple[set[Pt], list[tuple[Pt, int]]]:
    """Points where a track path must end on this layer (pad and via centres) and the escape discs
    ``(centre, radius_nm)`` around the net's own pads and vias that reach the layer."""
    esc_pts: set[Pt] = set()
    discs: list[tuple[Pt, int]] = []
    for ref in cm.net_pads(net):
        pc = cm.pad(ref)
        if layer in pc.layers:
            esc_pts.add(pc.center)
            x0, y0, x1, y1 = pc.ring.bbox
            discs.append((pc.center, max(x1 - x0, y1 - y0) // 2))
    for vi in cm.net_vias(net):
        via = cm.routing.vias[vi]
        if layer in cm.via_span(via):
            esc_pts.add(via.at)
            discs.append((via.at, via.size // 2))
    return esc_pts, discs


def _build_chains(pieces: list[_Piece], stops: set[Pt]) -> list[list[_Piece]]:
    """Link pieces end to end through points where exactly two pieces meet and nothing else attaches.
    Each chain is a list of pieces oriented in travel order; chains are canonical (see below)."""
    at: dict[Pt, list[int]] = defaultdict(list)
    for i, p in enumerate(pieces):
        at[p.a].append(i)
        at[p.b].append(i)
    used = [False] * len(pieces)

    def joint(pt: Pt, i: int) -> int | None:
        """The one other piece that continues through ``pt``, if the point is a plain two-piece joint."""
        if pt in stops:
            return None
        here = at[pt]
        if len(here) != 2:
            return None
        other = here[0] if here[1] == i else here[1]
        return None if other == i or used[other] else other

    def orient(i: int, start: Pt) -> _Piece:
        p = pieces[i]
        return p if p.a == start else _Piece(p.item, p.b, p.a, p.length)

    def walk(i: int, start: Pt) -> list[_Piece]:
        chain = [orient(i, start)]
        used[i] = True
        while True:
            end = chain[-1].b
            nxt = joint(end, i)
            if nxt is None:
                return chain
            used[nxt] = True
            i = nxt
            chain.append(orient(i, end))

    def is_open_end(pt: Pt, i: int) -> bool:
        return pt in stops or len(at[pt]) != 2

    chains: list[list[_Piece]] = []
    for i, p in enumerate(pieces):  # open chains first, from an end that is not a plain joint
        if used[i]:
            continue
        if is_open_end(p.a, i):
            chains.append(walk(i, p.a))
        elif is_open_end(p.b, i):
            chains.append(walk(i, p.b))
    for i, p in enumerate(pieces):  # what is left are closed loops
        if not used[i]:
            chains.append(walk(i, p.a))
    out: list[list[_Piece]] = []
    for c in chains:
        if c[0].item > c[-1].item:
            c = [_Piece(p.item, p.b, p.a, p.length) for p in reversed(c)]
        out.append(c)
    return sorted(out, key=lambda c: (c[0].item, c[-1].item))


def _sqrt_fraction(num: int) -> Fraction:
    """Square root of a non-negative integer to 40 digits, as an exact ``Fraction``."""
    with localcontext() as dc:
        dc.prec = 40
        return Fraction(Decimal(num).sqrt())


def _disc_span(a: Pt, b: Pt, c: Pt, radius: int) -> tuple[Fraction, Fraction] | None:
    """Parameters ``t`` in ``[0, 1]`` where ``a + t (b - a)`` is within ``radius`` of ``c``."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    wx, wy = a[0] - c[0], a[1] - c[1]
    aa = dx * dx + dy * dy
    bb = dx * wx + dy * wy
    cc = wx * wx + wy * wy - radius * radius
    disc = bb * bb - aa * cc
    if disc < 0 or aa == 0:
        return None
    sq = _sqrt_fraction(disc)
    lo = max(Fraction(0), (-bb - sq) / aa)
    hi = min(Fraction(1), (-bb + sq) / aa)
    return (lo, hi) if lo < hi else None


def _merge(spans: Sequence[tuple[Fraction, Fraction]]) -> list[tuple[Fraction, Fraction]]:
    out: list[tuple[Fraction, Fraction]] = []
    for s0, s1 in sorted(spans):
        if out and s0 <= out[-1][1]:
            if s1 > out[-1][1]:
                out[-1] = (out[-1][0], s1)
        else:
            out.append((s0, s1))
    return out


def _point_at(chain: Sequence[_Piece], cum: Sequence[int], s: Fraction) -> Pt:
    for i, p in enumerate(chain):
        if s <= cum[i] + p.length or i == len(chain) - 1:
            t = (s - cum[i]) / p.length if p.length else Fraction(0)
            t = min(max(t, Fraction(0)), Fraction(1))
            return (round(p.a[0] + t * (p.b[0] - p.a[0])), round(p.a[1] + t * (p.b[1] - p.a[1])))
    return chain[-1].b


class _Reference:
    """Which adjacent layers are references, and the plane copper they hold under a segment.

    A layer qualifies when its plane pours cover enough of the board and the fill is known. A plane zone
    that is hatched or that the file says is not filled makes the layer unknown (never refilled here).
    """

    def __init__(self, cm: CopperModel, plane: frozenset[str], min_cov: Fraction) -> None:
        self.cm, self.plane, self.min_cov = cm, plane, min_cov
        self._layers: dict[int, tuple[tuple[int, ...], tuple[int, ...]]] = {}

    def layers_for(self, layer: int) -> tuple[tuple[int, ...], tuple[int, ...]]:
        """``(qualifying, unknown)`` adjacent copper layers of ``layer``."""
        hit = self._layers.get(layer)
        if hit is None:
            qual: list[int] = []
            unk: list[int] = []
            for c in self.cm.adjacent_layers(layer):
                if self.cm.ref_unknown(c, self.plane):
                    unk.append(c)
                elif self.cm.plane_coverage(c, self.plane) >= self.min_cov:
                    qual.append(c)
            hit = (tuple(qual), tuple(unk))
            self._layers[layer] = hit
        return hit

    def covers(self, a: Pt, b: Pt, layer: int) -> list[CoverInterval]:
        out: list[CoverInterval] = []
        for c in self.layers_for(layer)[0]:
            for isl in self.cm.plane_islands(c, self.plane):
                for t0, t1 in segment_polygon_intervals(a, b, isl.ring):
                    out.append(CoverInterval(c, isl.id, isl.net, t0, t1))
        return out


def _analyse_chain(
    cm: CopperModel,
    ref: _Reference,
    escape_nm: int,
    min_void_nm: int,
    net: str,
    layer: int,
    chain: list[_Piece],
    discs: list[tuple[Pt, int]],
) -> tuple[_Chain | None, tuple[int, ...], tuple[int, ...]]:
    """Runs of one chain; ``(chain, qualifying, unknown)`` layers. ``None`` when no layer qualifies."""
    cum: list[int] = []
    total = 0
    covers: list[_Cover] = []
    qualifying, unknown = ref.layers_for(layer)
    if not qualifying:
        return None, qualifying, unknown
    for p in chain:
        cum.append(total)
        cv: CoverInterval
        for cv in ref.covers(p.a, p.b, layer):
            covers.append(
                _Cover(total + cv.t0 * p.length, total + cv.t1 * p.length, cv.layer, cv.island, cv.net)
            )
        total += p.length
    union = _merge([(c.s0, c.s1) for c in covers])
    gaps: list[tuple[Fraction, Fraction]] = []
    cur = Fraction(0)
    for s0, s1 in union:
        if s0 > cur:
            gaps.append((cur, s0))
        cur = max(cur, s1)
    if cur < total:
        gaps.append((cur, Fraction(total)))

    # parts of the path inside the escape discs of own pads and vias
    escaped: list[tuple[Fraction, Fraction]] = []
    for i, p in enumerate(chain):
        for centre, r in discs:
            span = _disc_span(p.a, p.b, centre, r + escape_nm)
            if span is not None:
                escaped.append((cum[i] + span[0] * p.length, cum[i] + span[1] * p.length))
    escaped = _merge(escaped)

    runs: list[_Run] = []
    starts_in: dict[int, int] = defaultdict(int)
    for g0, g1 in gaps:
        counted = g1 - g0
        for e0, e1 in escaped:
            lo, hi = max(g0, e0), min(g1, e1)
            if lo < hi:
                counted -= hi - lo
        length = round(counted)
        if length <= 0:
            continue
        before = [c for c in covers if c.s1 == g0]
        after = [c for c in covers if c.s0 == g1]
        net_a = _first_net(before)
        net_b = _first_net(after)
        if g0 == 0 or g1 == total or not before or not after:
            kind = "void"
        elif {c.net for c in before}.isdisjoint({c.net for c in after}):
            kind = "split"
        elif {c.island for c in before} & {c.island for c in after}:
            kind = "void"
        else:
            kind = "slot"
        if kind == "void" and length < min_void_nm:
            continue
        piece = max(i for i in range(len(chain)) if cum[i] <= g0)
        ordinal = starts_in[piece]
        starts_in[piece] += 1
        side = before[0] if before else after[0] if after else None
        ref_layer = side.layer if side is not None else (qualifying[0] if qualifying else layer)
        runs.append(
            _Run(
                kind,
                g0,
                g1,
                length,
                net_a,
                net_b,
                ref_layer,
                ordinal,
                piece,
                _point_at(chain, cum, (g0 + g1) / 2),
            )
        )
    return (
        _Chain(net, layer, tuple(chain), tuple(runs), (chain[0].a, chain[-1].b)),
        qualifying,
        unknown,
    )


def _first_net(covers: Sequence[_Cover]) -> str | None:
    nets = sorted({c.net for c in covers if c.net is not None})
    return nets[0] if nets else None


def _analyse(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> _Analysis | None:
    outer = ctx
    ctx = with_overrides(ctx, static, intent, PARAMS)
    plane = _plane_nets(ctx, static)
    scope = _scope(static, intent, ctx)
    if not scope:
        outer.not_applicable("no high-speed, clock or sensitive nets to judge")
        return None
    cm: CopperModel = (
        ctx.copper
        if isinstance(ctx.copper, CopperModel)
        else CopperModel(static, placement, routing, plane_nets=plane)
    )
    references: dict[Fraction, _Reference] = {}
    coverage: dict[str, Limit] = {}
    void_ref = ctx.limit_for("min_void_run_mm", PARAMS)
    min_void = mm_to_nm(float(void_ref.value))
    escape = mm_to_nm(float(ctx.param("escape_mm", PARAMS)))
    chains: list[_Chain] = []
    judged = 0
    no_ref: dict[str, set[int]] = defaultdict(set)
    unfilled_layers: set[int] = set()
    for net in scope:
        cov = ctx.limit_for("min_ref_coverage", PARAMS, (net_key(net),))
        coverage[net] = cov
        need = Fraction(str(float(cov.value)))
        ref = references.setdefault(need, _Reference(cm, plane, need))
        by_layer = _net_pieces(cm, net)
        for layer in sorted(by_layer):
            stops, discs = _terminals(cm, net, layer)
            for chain in _build_chains(by_layer[layer], stops):
                res, _qual, unk = _analyse_chain(cm, ref, escape, min_void, net, layer, chain, discs)
                unfilled_layers.update(unk)
                if res is None:
                    no_ref[cm.layers[layer]].add(layer)
                    continue
                judged += 1
                chains.append(res)
    for name in sorted(no_ref):
        ctx.unknown(
            "RET-PATH:no_reference_layer",
            f"{name}: no adjacent layer is a reference plane (plane copper under "
            f"{float(ctx.limit_for('min_ref_coverage', PARAMS).value):.0%} of the board is needed)",
        )
    for layer in sorted(unfilled_layers):
        ctx.unknown(
            "RET-PATH:ref_unknown",
            f"{cm.layers[layer]}: plane zone is hatched or has no fill; ask the user to refill it in KiCad",
        )
    return _Analysis(tuple(chains), judged, coverage, void_ref)


# --------------------------------------------------------------------------- rule


class RetPath(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 2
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
        found = _analyse(static, placement, routing, intent, ctx)
        if found is None:
            return []
        cm: CopperModel = (
            ctx.copper
            if isinstance(ctx.copper, CopperModel)
            else CopperModel(static, placement, routing, plane_nets=_plane_nets(ctx, static))
        )
        assert found.void_ref is not None
        min_void = mm_to_nm(float(found.void_ref.value))
        out: list[Violation] = []
        for ch in found.chains:
            for run in ch.runs:
                lim = found.void_ref if run.kind == "void" else found.coverage[ch.net]
                out.append(self._violation(static, cm, ch, run, min_void, lim))
        return out

    def _violation(
        self, static: BoardStatic, cm: CopperModel, ch: _Chain, run: _Run, min_void: int, lim: Limit
    ) -> Violation:
        piece = ch.pieces[run.piece]
        pads = _end_pads(cm, ch)
        keys: list[str] = []
        refs: list[str] = []
        pins: list[str] = []
        for ref in pads:
            fp = static.footprints[ref.fp]
            pins.append(f"{fp.ref}.{fp.pads[ref.pad].number}")
            if fp.key not in keys:
                keys.append(fp.key)
                refs.append(fp.ref)
        order = sorted(range(len(keys)), key=lambda i: keys[i])
        ratio = run.length / min_void
        cost = 1.0 + ratio if run.kind in ("split", "slot") else ratio
        return Violation(
            RULE_ID,
            tuple(keys[i] for i in order),
            tuple(refs[i] for i in order),
            f"{ch.net}|{cm.layers[ch.layer]}|{piece.item}|{run.ordinal}|{run.kind}",
            run.length,
            min_void if run.kind == "void" else None,
            "mm",
            run.mid,
            cost=cost,
            limit_ref=lim,
            side="bottom"
            if cm.layers[ch.layer] == "B.Cu"
            else "top"
            if cm.layers[ch.layer] == "F.Cu"
            else None,
            nets=(ch.net,),
            pins=tuple(sorted(set(pins))),
            extra={
                "kind": run.kind,
                "layer": cm.layers[ch.layer],
                "ref_layer": cm.layers[run.ref_layer],
                "net_a": run.net_a or "",
                "net_b": run.net_b or "",
                "chain": ch.key,
                "item": piece.item,
            },
        )

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances: track paths of scope nets that have a reference layer; fired: paths with a run."""
        found = _analyse(static, placement, routing, intent, ctx)
        if found is None:
            return 0, 0
        fired = {str(v.extra.get("chain", "")) for v in violations}
        return found.judged, len(fired)

    def hint(self, v: Violation) -> str:
        x = v.extra
        net, layer, ref = str(x["net_a"]), str(x["layer"]), str(x["ref_layer"])
        length = f"{nm_to_mm(v.measured):.3f}"
        sig = v.nets[0] if v.nets else "signal"
        kind = str(x["kind"])
        if kind == "split":
            return (
                f"{sig} on {layer} crosses a split between {net} and {x['net_b']} on {ref} "
                f"({length} mm gap): add a stitching capacitor or reroute over one plane."
            )
        if kind == "slot":
            return (
                f"{sig} on {layer} crosses a {length} mm slot in the {net} plane on {ref}: "
                "bridge the slot or reroute."
            )
        return (
            f"{sig} on {layer} runs {length} mm over a void in the plane on {ref} (limit "
            f"{nm_to_mm(v.limit or 0):.3f} mm): reroute over solid plane or move the vias that cut it."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        item = str(v.extra.get("item", ""))
        if v.extra.get("kind") == "split" and v.extra.get("net_b"):
            return [
                FixAction(
                    "add_part",
                    {"part": "stitching_capacitor", "net": v.nets[0], "net_b": str(v.extra["net_b"])},
                ),
                FixAction("reroute_hint", {"net": v.nets[0], "uuid": item}),
            ]
        return [FixAction("reroute_hint", {"net": v.nets[0], "uuid": item})]


def _end_pads(cm: CopperModel, ch: _Chain) -> list[PadRef]:
    """For each end of the chain, the nearest pad of the net (the part the path leaves or arrives at)."""
    pads = cm.net_pads(ch.net)
    out: list[PadRef] = []
    for end in ch.ends:
        best: tuple[int, PadRef] | None = None
        for ref in pads:
            c = cm.pad(ref).center
            d2 = (c[0] - end[0]) ** 2 + (c[1] - end[1]) ** 2
            if best is None or (d2, ref) < best:
                best = (d2, ref)
        if best is not None and best[1] not in out:
            out.append(best[1])
    return out


REGISTRY.register(RetPath())
