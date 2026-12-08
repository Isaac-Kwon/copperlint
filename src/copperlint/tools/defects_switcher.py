# ruff: noqa: E501
"""Known-defect generators for the switching-regulator rules (PWR-SW-CLEAR, PWR-SW-SHIELD).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule that
must fire, and sweeps the magnitude against the rule's resolved limit (1.1x, 2x, 5x, plus a 0.9x control that must
stay quiet). They read approved ``regulators`` entries, so a board with none yields skips with the reason: run the
recall harness with ``--intent-dir`` to supply them.

* ``sw_victim_near``: a short piece of a sensitive net laid beside the longest switch-node track at a gap of the
  clearance limit divided by 1.1, 2, 5 (control: limit / 0.9) (PWR-SW-CLEAR).
* ``sw_victim_under``: the same piece on an adjacent layer, directly beside the switch-node track in plan view at a
  gap of the margin divided by 1.1, 2, 5 (PWR-SW-SHIELD).

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

from copperlint.copper import Capsule
from copperlint.core.model import Track
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _hiz as hz
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.registry import REGISTRY
from copperlint.tools import defects as D
from copperlint.tools.defects_m2 import (
    copper_of,
    labels,
    perp_nm,
    pick,
    seg_len,
    skips,
    stable_uuid,
    with_tracks,
)

Result = D.Result
Skip = D.Skip
PIECE_MM: Final = 1.5
"""Length of the injected piece of the sensitive net."""
VICTIM_WIDTH_MM: Final = 0.15


@dataclass(frozen=True, slots=True)
class _Cand:
    entry: str
    ic: str
    net: str
    """Sensitive net the piece belongs to."""
    track: int
    layer: str
    side: int
    """Which side of the switch track (+1 / -1) is free."""


def _candidates(ctx: D.BoardCtx, limit_mm: float, rule: str, adjacent: bool = False) -> list[_Cand]:
    model = copper_of(ctx)
    rctx = RuleContext("PWR-SW-CLEAR", 1.0, {}, facts=ctx.facts, params={})
    regs = sw.read_regulators(ctx.static, ctx.intent, rctx, "PWR-SW-CLEAR")
    out: list[_Cand] = []
    quiet = ctx.base_refs(rule)
    for reg in regs:
        if static_ref(ctx, reg) in quiet:
            continue  # the baseline already reports this regulator: the sweep would not isolate the injection
        sens = sorted(sw.sensitive_nets(ctx.static, ctx.intent, rctx, reg))
        if not sens:
            continue
        tracks = [
            (seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end), i)
            for n in reg.switch_nets
            for i in model.net_tracks(n)
        ]
        tracks = [t for t in tracks if t[0] >= mm_to_nm(0.6)]
        if not tracks:
            continue
        _, ti = max(tracks)
        t = ctx.routing.tracks[ti]
        layer = model.layer_of(t.layer)
        if layer is None:
            continue
        if adjacent:
            adj = model.adjacent_layers(layer)
            if not adj:
                continue
            layer = adj[0]  # the piece goes on the next layer: that is where room is needed
        reach = mm_to_nm(limit_mm * 1.2 + 0.4)
        for side in (1, -1):
            mid = ((t.start[0] + t.end[0]) // 2, (t.start[1] + t.end[1]) // 2)
            nx, ny = perp_nm(t.start, t.end, reach)
            probe = Capsule(mid, (mid[0] + side * nx, mid[1] + side * ny), mm_to_nm(0.1))
            clear = True
            for other in sens:  # only sensitive copper is judged: the rest may sit anywhere
                if hz.min_gap(
                    [probe], hz.net_shapes(model, other, layer, hz.grow((*probe.a, *probe.b), reach)), 1
                ):
                    clear = False
                    break
            if clear:
                out.extend(
                    _Cand(reg.id, ctx.static.footprints[reg.ic].ref, n, ti, t.layer, side) for n in sens[:8]
                )
                break
    return sorted(out, key=lambda c: (c.entry, c.net))


def static_ref(ctx: D.BoardCtx, reg: sw.Regulator) -> str:
    return ctx.static.footprints[reg.ic].ref


def _piece(ctx: D.BoardCtx, c: _Cand, gap: int, layer: str, kind: str, variant: int, f: float) -> Track:
    t = ctx.routing.tracks[c.track]
    half = min(mm_to_nm(PIECE_MM), seg_len(t.start, t.end)) // 2
    mid = ((t.start[0] + t.end[0]) // 2, (t.start[1] + t.end[1]) // 2)
    off = gap + t.width // 2 + mm_to_nm(VICTIM_WIDTH_MM) // 2
    nx, ny = perp_nm(t.start, t.end, off)
    ax, ay = (t.end[0] - t.start[0], t.end[1] - t.start[1])
    ln = max(seg_len(t.start, t.end), 1)
    dx, dy = round(ax * half / ln), round(ay * half / ln)
    cx, cy = mid[0] + c.side * nx, mid[1] + c.side * ny
    return Track(
        (cx - dx, cy - dy),
        (cx + dx, cy + dy),
        mm_to_nm(VICTIM_WIDTH_MM),
        layer,
        c.net,
        stable_uuid(kind, variant, round(f * 10)),
    )


def _make(
    ctx: D.BoardCtx,
    variant: int,
    kind: str,
    rule: str,
    param: str,
    layer_of: Callable[[D.BoardCtx, _Cand], str | None],
) -> list[Result]:
    limit = ctx.limits.mm(rule, param) or 0
    if not limit:
        return skips(kind, variant, f"{param} is 0")
    cands = _candidates(ctx, nm_to_mm(limit), rule, rule == "PWR-SW-SHIELD")
    if not cands:
        return skips(
            kind,
            variant,
            "no approved regulators entry with a sensitive net and free room beside a switch-node track (supply one with --intent-dir)",
        )
    first: _Cand | None = pick(ctx, kind, cands, variant)
    if first is None:
        return skips(kind, variant, "no further regulator for this variant")
    c: _Cand | None = None
    for cand in [first, *(x for x in cands if x is not first)]:
        lay = layer_of(ctx, cand)
        if lay is not None and _isolated(ctx, cand, lay, rule, limit, kind, variant):
            c, layer = cand, lay
            break
    if c is None:
        return skips(
            kind, variant, "no regulator where the injected piece is the only thing near its switch node"
        )
    out: list[Result] = []
    for label, f in labels():
        gap = round(limit / f)
        piece = _piece(ctx, c, gap, layer, kind, variant, f)
        routing = with_tracks(ctx.routing, add=[piece])
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, rule, "SOFT", (), (), gap, limit, "mm",
                routing=routing, nets=(c.net,),
                note=f"{c.net} laid {nm_to_mm(gap):g} mm from the switch node of {c.entry} on {layer}",
            )
        )  # fmt: skip
    return out


def gen_sw_victim_near(ctx: D.BoardCtx, variant: int) -> list[Result]:
    return _make(
        ctx, variant, "sw_victim_near", "PWR-SW-CLEAR", "min_clearance_mm", lambda _c, cand: cand.layer
    )


def _adjacent(ctx: D.BoardCtx, cand: _Cand) -> str | None:
    model = copper_of(ctx)
    layer = model.layer_of(cand.layer)
    if layer is None:
        return None
    adj = model.adjacent_layers(layer)
    return model.layers[adj[0]] if adj else None


def gen_sw_victim_under(ctx: D.BoardCtx, variant: int) -> list[Result]:
    return _make(ctx, variant, "sw_victim_under", "PWR-SW-SHIELD", "margin_mm", _adjacent)


GENERATORS_SWITCHER: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "sw_victim_near": gen_sw_victim_near,
    "sw_victim_under": gen_sw_victim_under,
}

RULE_OF_KIND_SWITCHER: Final[Mapping[str, str]] = {
    "sw_victim_near": "PWR-SW-CLEAR",
    "sw_victim_under": "PWR-SW-SHIELD",
}


def _isolated(ctx: D.BoardCtx, c: _Cand, layer: str, rule: str, limit: int, kind: str, variant: int) -> bool:
    """The control (limit / 0.9) is quiet and the 1.1x piece fires for this regulator: other copper beside the
    switch node does not decide the result."""
    rule_obj = REGISTRY.get(rule)
    for f, fires in ((D.CONTROL_FACTOR, False), (1.1, True)):
        routing = with_tracks(ctx.routing, add=[_piece(ctx, c, round(limit / f), layer, kind, variant, f)])
        rctx = RuleContext(rule, 1.0, {}, facts=ctx.facts, params={})
        found = rule_obj.violations(ctx.static, ctx.placement, routing, ctx.intent, rctx)
        mine = [v for v in found if v.extra.get("entry") == c.entry and v.extra.get("net") == c.net]
        if bool(mine) != fires:
            return False
    return True
