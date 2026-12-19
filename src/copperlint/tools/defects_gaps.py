# ruff: noqa: E501
"""Known-defect generators for rules that had none: MS-PIN-GND, STAR-RETURN, REF-KELVIN, MS-DIG-AWAY,
MS-STACK-OVERLAP, PWR-FB-ROUTE, PWR-LOOP-VIA, PWR-LOOP-IMAGE.

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule that
must fire, and (where the rule measures a length) sweeps the magnitude against the rule's resolved limit (1.1x,
2x, 5x, plus a 0.9x control that must stay quiet). All of them read approved intent entries, so a board with none
yields skips with the reason: run the recall harness with ``--intent-dir`` to supply them. Every candidate is
checked against the rule itself before it is offered, so a defect the rule cannot see on this board becomes a
skip, not a miss.

* ``pingnd_wrong``: a ground pin of a converter with a ground pin policy is moved to another net (MS-PIN-GND);
* ``star_shared``: the copper of a load listed in ``return_pins`` of a ``ground_domains`` entry is replaced by one
  stub that tees into the existing copper, so its return shares a stretch with the sense path (STAR-RETURN);
* ``kelvin_shared``: the same for a load on the ground net of a ``references`` entry (REF-KELVIN);
* ``digaway_parallel``: a piece of digital copper laid beside an analog victim track on the same layer, its
  coupled length swept against ``max_coupled_mm`` (MS-DIG-AWAY);
* ``stack_overlap``: a piece of digital copper laid over an analog track on the next layer, swept against
  ``max_overlap_mm`` (MS-STACK-OVERLAP);
* ``fb_near_switch``: a piece of the feedback net laid beside the switch-node copper at the clearance limit divided
  by 1.1, 2, 5 (PWR-FB-ROUTE, the switch-node check; the length, inductor and tap checks have no generator);
* ``loop_via``: one track of a hot-loop path is changed to a detour over the other outer layer with two vias
  (PWR-LOOP-VIA);
* ``loop_noplane``: the ground plane zones are taken away so the hot loop has no image plane (PWR-LOOP-IMAGE).

IMPEDANCE and ACCAP have no generator: an impedance defect needs a changed stack-up or track width and ACCAP
needs a capacitor-value edit; neither is a placement or copper move.

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing, Track, Via
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin import _hotloop as hl
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.registry import REGISTRY
from copperlint.tools import defects as D
from copperlint.tools.defects_m2 import (
    copper_of,
    labels,
    lerp,
    outer_layers,
    perp_nm,
    pick,
    plane_nets,
    seg_len,
    skips,
    stable_uuid,
    unit_nm,
    with_tracks,
)
from copperlint.tools.defects_switcher import _Cand, _piece

Result = D.Result
Skip = D.Skip
TRIES: Final = 6
"""Candidates tried per variant before the generator gives up."""
VIA_SIZE_MM: Final = 0.6
VIA_DRILL_MM: Final = 0.3
LOOP_DETOUR_MIN_MM: Final = 2.0


def _rctx(ctx: D.BoardCtx, rule: str) -> RuleContext:
    return RuleContext(rule, 1.0, {}, facts=ctx.facts, params={})


def _run(
    ctx: D.BoardCtx,
    rule: str,
    *,
    static: BoardStatic | None = None,
    routing: Routing | None = None,
    placement: Placement | None = None,
    intent: Mapping[str, Any] | None = None,
) -> list[Violation]:
    return REGISTRY.get(rule).violations(
        static or ctx.static,
        placement or ctx.placement,
        routing or ctx.routing,
        intent if intent is not None else ctx.intent,
        _rctx(ctx, rule),
    )


def _ids(vs: Sequence[Violation]) -> set[tuple[Any, ...]]:
    return {(v.refs, v.nets, v.pins, round(v.measured, -3)) for v in vs}


def _new(ctx: D.BoardCtx, rule: str, **edit: Any) -> list[Violation]:
    """Violations of ``rule`` that the edited board has and the unmodified one does not."""
    before = _ids(_run(ctx, rule))
    return [v for v in _run(ctx, rule, **edit) if _ids([v]).isdisjoint(before)]


def _foot(a: tuple[int, int], b: tuple[int, int], p: tuple[int, int]) -> tuple[int, int]:
    """Foot of the perpendicular from ``p`` on the segment a-b (clamped to the segment)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    d2 = dx * dx + dy * dy
    if d2 == 0:
        return a
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / d2))
    return (round(a[0] + dx * t), round(a[1] + dy * t))


def _pad_layer(static: BoardStatic, pad: PadRef) -> str:
    layers = static.footprints[pad.fp].pads[pad.pad].layers
    return "F.Cu" if "F.Cu" in layers else next((x for x in layers if x.endswith(".Cu")), "F.Cu")


def _tee(ctx: D.BoardCtx, pad: PadRef, net: str, rank: int, kind: str, variant: int) -> Routing | None:
    """A copy of the routing where the copper touching ``pad`` is replaced by one stub to the ``rank``-th nearest
    other track of ``net`` on the pad's layer (that track is split at the foot of the stub)."""
    centre = mx.pad_at(ctx.static, ctx.placement, pad)
    layer = _pad_layer(ctx.static, pad)
    half = max(ctx.static.footprints[pad.fp].pads[pad.pad].size) // 2 + 1000
    touching = {
        i
        for i, t in enumerate(ctx.routing.tracks)
        if t.net == net
        and any(abs(p[0] - centre[0]) <= half and abs(p[1] - centre[1]) <= half for p in (t.start, t.end))
    }
    rest = [
        (i, t)
        for i, t in enumerate(ctx.routing.tracks)
        if t.net == net and t.layer == layer and i not in touching
    ]
    scored = sorted(
        ((math.dist(_foot(t.start, t.end, centre), centre), i, t) for i, t in rest),
        key=lambda x: (x[0], x[1]),
    )
    if rank >= len(scored):
        return None
    _, idx, tgt = scored[rank]
    foot = _foot(tgt.start, tgt.end, centre)
    if seg_len(foot, centre) == 0:
        return None
    width = max((ctx.routing.tracks[i].width for i in touching), default=tgt.width)
    stub = Track(centre, foot, width, layer, net, stable_uuid(kind, variant, rank))
    parts = [tgt]
    if foot not in (tgt.start, tgt.end):
        parts = [
            dataclasses.replace(tgt, end=foot),
            dataclasses.replace(tgt, start=foot, uuid=stable_uuid(kind, variant, 100 + rank)),
        ]
    tracks: list[Track] = []
    for i, t in enumerate(ctx.routing.tracks):
        if i in touching:
            continue
        tracks.extend(parts if i == idx else (t,))
    tracks.append(stub)
    return dataclasses.replace(ctx.routing, tracks=tuple(tracks))


# --------------------------------------------------------------------------- MS-PIN-GND


def gen_pingnd_wrong(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind, rule = "pingnd_wrong", "MS-PIN-GND"
    convs = [
        c for c in mx.read_converters(ctx.static, ctx.intent, _rctx(ctx, rule), rule) if c.policy and c.ground
    ]
    cands = [(c, p) for c in convs for p in c.ground if mx.net_of(ctx.static, p)]
    names = [n.name for n in ctx.static.nets]
    kinds = {n["name"]: n["kind"] for n in ctx.facts.get("nets", ())}
    first = pick(ctx, kind, cands, variant)
    if first is None:
        return skips(
            kind,
            variant,
            "no approved data_converters entry with a ground pin policy and ground pins on nets (supply one with --intent-dir)",
            ["wrong_net"],
        )
    for c, pad in [first, *(x for x in cands if x is not first)]:
        cur = mx.net_of(ctx.static, pad)
        others = sorted((n for n in names if n != cur), key=lambda n: (kinds.get(n) != "ground", n))
        for new in others[:TRIES]:
            fp = ctx.static.footprints[pad.fp]
            pads = tuple(
                dataclasses.replace(p, net=new) if i == pad.pad else p for i, p in enumerate(fp.pads)
            )
            fps = tuple(
                dataclasses.replace(fp, pads=pads) if i == pad.fp else f
                for i, f in enumerate(ctx.static.footprints)
            )
            static = dataclasses.replace(ctx.static, footprints=fps)
            hits = [
                v
                for v in _new(ctx, rule, static=static)
                if v.extra.get("problem") == "wrong_net" and v.pins == (mx.pad_name(ctx.static, pad),)
            ]
            if hits:
                return [
                    D._base_defect(
                        ctx, kind, variant, "wrong_net", None, rule, "SOFT", (fp.ref,), (fp.ref,), None, None, "count",
                        static=static, nets=(new,),
                        note=f"{mx.pad_name(ctx.static, pad)} of {c.id} moved from {cur} to {new}",
                    )
                ]  # fmt: skip
    return skips(kind, variant, "no ground pin whose move to another net the rule reports", ["wrong_net"])


# --------------------------------------------------------------------------- STAR-RETURN, REF-KELVIN


def _shared(
    ctx: D.BoardCtx, kind: str, rule: str, variant: int, loads: Sequence[tuple[str, PadRef, str]], why: str
) -> list[Result]:
    """``loads``: (entry id, load pad, net). Offers the first load whose tee the rule reports."""
    first = pick(ctx, kind, list(loads), variant)
    if first is None:
        return skips(kind, variant, why, ["shared"])
    for eid, pad, net in [first, *(x for x in loads if x is not first)]:
        for rank in range(TRIES):
            routing = _tee(ctx, pad, net, rank, kind, variant)
            if routing is None:
                break
            hits = [v for v in _new(ctx, rule, routing=routing) if net in v.nets]
            if hits:
                fp = ctx.static.footprints[pad.fp]
                return [
                    D._base_defect(
                        ctx, kind, variant, "shared", None, rule, "SOFT", (fp.ref,), (fp.ref,),
                        hits[0].measured, hits[0].limit, "mm", routing=routing, nets=(net,),
                        note=f"{mx.pad_name(ctx.static, pad)} of {eid} returns through copper shared with the sense path",
                    )
                ]  # fmt: skip
    return skips(
        kind,
        variant,
        "no load whose copper can be teed into the sense path so that the rule reports it",
        ["shared"],
    )


def gen_star_shared(ctx: D.BoardCtx, variant: int) -> list[Result]:
    rule = "STAR-RETURN"
    loads = []
    for gd in mx.read_ground_domains(ctx.static, ctx.intent, mx.quiet(_rctx(ctx, rule)), rule):
        if gd.star_pad is None or not gd.sense:
            continue
        net = mx.net_of(ctx.static, gd.star_pad)
        loads += [(gd.id, p, net) for p in gd.returns if net and mx.net_of(ctx.static, p) == net]
    return _shared(
        ctx,
        "star_shared",
        rule,
        variant,
        loads,
        "no approved ground_domains entry with star_point, sense_pins and return_pins (supply one with --intent-dir)",
    )


def gen_kelvin_shared(ctx: D.BoardCtx, variant: int) -> list[Result]:
    rule = "REF-KELVIN"
    model = copper_of(ctx)
    roles = mx.roles_of(ctx.facts)
    loads = []
    for ref in mx.read_references(ctx.static, ctx.intent, mx.quiet(_rctx(ctx, rule)), rule):
        if ref.ground is None or ref.returns is None:
            continue
        net = mx.net_of(ctx.static, ref.ground)
        if net is None or mx.net_of(ctx.static, ref.returns) != net:
            continue
        for p in model.net_pads(net):
            fp = ctx.static.footprints[p.fp]
            if p.fp not in (ref.row, ref.returns.fp) and roles.get(fp.key) in ("ic", "connector"):
                loads.append((ref.id, p, net))
    return _shared(
        ctx,
        "kelvin_shared",
        rule,
        variant,
        loads,
        "no approved references entry with ground_pin and return_pin and another ic or connector on that net (supply one with --intent-dir)",
    )


# --------------------------------------------------------------------------- MS-DIG-AWAY, MS-STACK-OVERLAP


@dataclasses.dataclass(frozen=True, slots=True)
class _Pair:
    victim: str
    aggressor: str
    track: int


def _pairs(ctx: D.BoardCtx, rule: str) -> list[_Pair]:
    model = copper_of(ctx)
    rc = mx.quiet(_rctx(ctx, rule))
    if rule == "MS-DIG-AWAY":
        victims = sorted(mx.victim_nets(ctx.static, ctx.intent, rc))
        dom = mx.net_domains(ctx.static, ctx.intent, rc)
        aggressors = sorted(n for n in dom.digital if n not in victims)
    else:
        dom = mx.net_domains(ctx.static, ctx.intent, rc)
        victims = sorted(dom.analog)
        aggressors = sorted(dom.digital - dom.analog)
    out: list[_Pair] = []
    for v in victims:
        idx = sorted(
            model.net_tracks(v),
            key=lambda i: (-seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end), i),
        )
        if idx:
            out.extend(_Pair(v, a, idx[0]) for a in aggressors)
    return out


def _agg_piece(
    ctx: D.BoardCtx, p: _Pair, length: int, offset: int, layer: str, kind: str, variant: int, f: float
) -> Track:
    t = ctx.routing.tracks[p.track]
    ux, uy = unit_nm(t.start, t.end, length)
    ox, oy = perp_nm(t.start, t.end, offset)
    a = (t.start[0] + ox, t.start[1] + oy)
    return Track(
        a, (a[0] + ux, a[1] + uy), t.width, layer, p.aggressor, stable_uuid(kind, variant, round(f * 10))
    )


def _overlay(ctx: D.BoardCtx, variant: int, kind: str, rule: str, param: str) -> list[Result]:
    limit = ctx.limits.mm(rule, param) or 0
    pairs = _pairs(ctx, rule)
    if not pairs or not limit:
        return skips(
            kind,
            variant,
            "no approved intent with an analog victim and a digital net, or the limit is 0 (supply intent with --intent-dir)",
        )
    model = copper_of(ctx)
    first = pick(ctx, kind, pairs, variant)
    for p in [first, *(x for x in pairs if x is not first)][:TRIES]:
        t = ctx.routing.tracks[p.track]
        tl = seg_len(t.start, t.end)
        lay = model.layer_of(t.layer)
        if lay is None:
            continue
        if rule == "MS-STACK-OVERLAP":
            adj = model.adjacent_layers(lay)
            if not adj:
                continue
            layer, offset = model.layers[adj[0]], 0
        else:
            layer = t.layer
            spacing = ctx.limits.get(rule, "spacing_w") or 3.0
            offset = round(0.5 * float(spacing) * t.width)

        def measured(
            length: int, f: float = 1.0, p: _Pair = p, layer: str = layer, offset: int = offset
        ) -> int | None:
            routing = with_tracks(
                ctx.routing, add=[_agg_piece(ctx, p, length, offset, layer, kind, variant, f)]
            )
            got = [
                v
                for v in _run(ctx, rule, routing=routing)
                if v.nets == (p.victim, p.aggressor) or set(v.nets) == {p.victim, p.aggressor}
            ]
            return got[0].measured if got else None

        probe = min(tl, 2 * limit)
        m = measured(probe)
        if m is None or probe <= 0:
            continue
        extra = m - probe  # round caps and widths add to the coupled length
        out: list[Result] = []
        for label, f in labels():
            length = round(f * limit) - extra
            if length <= 0 or length > tl:
                out.append(
                    Skip(
                        kind,
                        variant,
                        label,
                        f"the longest {p.victim} track ({nm_to_mm(tl):g} mm) cannot carry {nm_to_mm(round(f * limit)):g} mm of coupled length",
                    )
                )
                continue
            routing = with_tracks(
                ctx.routing, add=[_agg_piece(ctx, p, length, offset, layer, kind, variant, f)]
            )
            out.append(
                D._base_defect(
                    ctx, kind, variant, label, f, rule, "SOFT", (), (), round(f * limit), limit, "mm",
                    routing=routing, nets=(p.victim, p.aggressor),
                    note=f"{p.aggressor} laid {nm_to_mm(round(f * limit)):g} mm along {p.victim} on {layer}",
                )
            )  # fmt: skip
        return out
    return skips(kind, variant, "no victim track long enough for the injected piece to be the only coupling")


def gen_digaway_parallel(ctx: D.BoardCtx, variant: int) -> list[Result]:
    return _overlay(ctx, variant, "digaway_parallel", "MS-DIG-AWAY", "max_coupled_mm")


def gen_stack_overlap(ctx: D.BoardCtx, variant: int) -> list[Result]:
    return _overlay(ctx, variant, "stack_overlap", "MS-STACK-OVERLAP", "max_overlap_mm")


# --------------------------------------------------------------------------- PWR-FB-ROUTE


def gen_fb_near_switch(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind, rule = "fb_near_switch", "PWR-FB-ROUTE"
    limit = ctx.limits.mm(rule, "min_clearance_mm") or 0
    rc = _rctx(ctx, rule)
    model = copper_of(ctx)
    cands: list[_Cand] = []
    for reg in sw.read_regulators(ctx.static, ctx.intent, rc, rule):
        if reg.feedback_net is None:
            continue
        tr = [
            (seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end), i)
            for n in reg.switch_nets
            for i in model.net_tracks(n)
        ]
        tr = [x for x in tr if x[0] >= mm_to_nm(0.6)]
        if tr:
            ti = max(tr)[1]
            cands += [
                _Cand(
                    reg.id,
                    ctx.static.footprints[reg.ic].ref,
                    reg.feedback_net,
                    ti,
                    ctx.routing.tracks[ti].layer,
                    s,
                )
                for s in (1, -1)
            ]
    if not cands or not limit:
        return skips(
            kind,
            variant,
            "no approved regulators entry with a feedback net and a routed switch node (supply one with --intent-dir)",
        )
    first = pick(ctx, kind, cands, variant)
    for c in [first, *(x for x in cands if x is not first)]:

        def hits(f: float, c: _Cand = c) -> list[Violation]:
            routing = with_tracks(
                ctx.routing, add=[_piece(ctx, c, round(limit / f), c.layer, kind, variant, f)]
            )
            return [
                v
                for v in _run(ctx, rule, routing=routing)
                if v.extra.get("entry") == c.entry and v.extra.get("kind") == "switch_node"
            ]

        if hits(1.1) and not hits(D.CONTROL_FACTOR):
            out: list[Result] = []
            for label, f in labels():
                gap = round(limit / f)
                routing = with_tracks(ctx.routing, add=[_piece(ctx, c, gap, c.layer, kind, variant, f)])
                out.append(
                    D._base_defect(
                        ctx, kind, variant, label, f, rule, "SOFT", (c.ic,), (), gap, limit, "mm",
                        routing=routing,
                        note=f"{c.net} laid {nm_to_mm(gap):g} mm from the switch node of {c.entry}",
                    )
                )  # fmt: skip
            return out
    return skips(
        kind, variant, "no regulator where the injected piece is the only thing near its switch node"
    )


# --------------------------------------------------------------------------- PWR-LOOP-VIA, PWR-LOOP-IMAGE


def gen_loop_via(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind, rule = "loop_via", "PWR-LOOP-VIA"
    model = copper_of(ctx)
    loops, _ = hl.read_loop_copper(model, ctx.static, ctx.intent, mx.quiet(_rctx(ctx, rule)), rule)
    outer = outer_layers(ctx)
    cands: list[tuple[str, int]] = []
    for lp in loops:
        for path in lp.paths:
            for a, b in zip(path.points, path.points[1:], strict=False):
                if a.layer != b.layer or model.layers[a.layer] not in outer:
                    continue
                for i, t in enumerate(ctx.routing.tracks):
                    ends = {t.start, t.end}
                    if (
                        t.layer == model.layers[a.layer]
                        and ends == {(a.x, a.y), (b.x, b.y)}
                        and seg_len(t.start, t.end) >= mm_to_nm(LOOP_DETOUR_MIN_MM)
                    ):
                        cands.append((lp.id, i))
    if not cands:
        return skips(
            kind,
            variant,
            "no approved hot_loops entry whose copper path has a straight track on an outer layer (supply one with --intent-dir)",
            ["detour"],
        )
    first = pick(ctx, kind, sorted(set(cands)), variant)
    for lid, i in [first, *(x for x in sorted(set(cands)) if x != first)][:TRIES]:
        t = ctx.routing.tracks[i]
        other = outer[1] if t.layer == outer[0] else outer[0]
        m1, m2 = lerp(t.start, t.end, 1 / 3), lerp(t.start, t.end, 2 / 3)
        mk = lambda a, b, layer, k, t=t: Track(a, b, t.width, layer, t.net, stable_uuid(kind, variant, k))  # noqa: E731
        pieces = [mk(t.start, m1, t.layer, 1), mk(m1, m2, other, 2), mk(m2, t.end, t.layer, 3)]
        vias = [
            Via(
                m,
                mm_to_nm(VIA_SIZE_MM),
                mm_to_nm(VIA_DRILL_MM),
                outer,
                net=t.net,
                uuid=stable_uuid(kind, variant, 10 + k),
            )
            for k, m in enumerate((m1, m2))
        ]
        routing = with_tracks(ctx.routing, replace_index={i: pieces}, add_vias=vias)
        got = [v for v in _new(ctx, rule, routing=routing) if v.extra.get("loop") == lid]
        if got:
            return [
                D._base_defect(
                    ctx, kind, variant, "detour", None, rule, "SOFT", (got[0].refs[0],), (), got[0].measured, got[0].limit, "count",
                    routing=routing, note=f"a track of hot loop {lid} detours over {other} through two vias",
                )
            ]  # fmt: skip
    return skips(kind, variant, "no hot-loop track where a detour is the shortest copper path", ["detour"])


def gen_loop_noplane(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind, rule = "loop_noplane", "PWR-LOOP-IMAGE"
    planes = plane_nets(ctx)
    zones = tuple(z for z in ctx.routing.zones if z.net not in planes)
    if len(zones) == len(ctx.routing.zones):
        return skips(kind, variant, "the board has no plane zone to take away", ["no_plane"])
    routing = dataclasses.replace(ctx.routing, zones=zones)
    got = _new(ctx, rule, routing=routing)
    if not got:
        return skips(
            kind,
            variant,
            "no approved hot_loops entry runs over a plane on this board (supply one with --intent-dir)",
            ["no_plane"],
        )
    v = got[0]
    return [
        D._base_defect(
            ctx, kind, variant, "no_plane", None, rule, "SOFT", v.refs[:1], (), v.measured, v.limit, "mm",
            routing=routing, note="the ground plane zones are taken away from the board copy",
        )
    ]  # fmt: skip


GENERATORS_GAPS: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "pingnd_wrong": gen_pingnd_wrong,
    "star_shared": gen_star_shared,
    "kelvin_shared": gen_kelvin_shared,
    "digaway_parallel": gen_digaway_parallel,
    "stack_overlap": gen_stack_overlap,
    "fb_near_switch": gen_fb_near_switch,
    "loop_via": gen_loop_via,
    "loop_noplane": gen_loop_noplane,
}

RULE_OF_KIND_GAPS: Final[Mapping[str, str]] = {
    "pingnd_wrong": "MS-PIN-GND",
    "star_shared": "STAR-RETURN",
    "kelvin_shared": "REF-KELVIN",
    "digaway_parallel": "MS-DIG-AWAY",
    "stack_overlap": "MS-STACK-OVERLAP",
    "fb_near_switch": "PWR-FB-ROUTE",
    "loop_via": "PWR-LOOP-VIA",
    "loop_noplane": "PWR-LOOP-IMAGE",
}
