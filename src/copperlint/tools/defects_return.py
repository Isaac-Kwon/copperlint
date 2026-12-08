# ruff: noqa: E501
"""Known-defect generators for the return-path rules (RET-VIA, ANTIPAD-WEB).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule that
must fire, and sweeps the magnitude (1.1x, 2x, 5x, plus a 0.9x control that must stay quiet).

* ``return_via_far``: the return vias within reach of a layer-changing signal via, pushed out along their own rays
  until the nearest is 1.1x, 2x, 5x the distance limit away (control 0.9x) (RET-VIA).
* ``web_squeeze``: a new via of the same net next to a signal via of a scope net, with its antipad cut into the plane
  fill, with a short piece of the net's track crossing the web on the next layer, so that the copper web between the two antipads is the web limit divided by 1.1, 2, 5 (control: limit / 0.9)
  (ANTIPAD-WEB). The old antipad's size is read from the fill.

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import replace
from fractions import Fraction
from typing import Final

from copperlint.copper.kernels import segment_polygon_intervals
from copperlint.core.model import Polygon, Track, Via
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin import antipad_web as aw
from copperlint.rules.builtin import ret_via as rv
from copperlint.tools import defects as D
from copperlint.tools.defects_m2 import (
    _keyhole,  # pyright: ignore[reportPrivateUsage]
    copper_of,
    labels,
    pick,
    plane_nets,
    skips,
    stable_uuid,
)

Result = D.Result
Skip = D.Skip

DIRECTIONS: Final = ((1, 0), (-1, 0), (0, 1), (0, -1), (3, 4), (-3, 4), (3, -4), (-3, -4))
"""Unit-ish vectors tried for the new via (the 3-4-5 ones keep exact lengths)."""


def _scope_mode(ctx: D.BoardCtx, rule: str) -> str:
    return str(ctx.limits.get(rule, "scope", "classified"))


def _rule_ctx(ctx: D.BoardCtx, rule: str) -> RuleContext:
    return RuleContext(rule, 1.0, {}, facts=ctx.facts, params={"scope": _scope_mode(ctx, rule)})


# --------------------------------------------------------------------------- RET-VIA


def gen_return_via_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "return_via_far"
    found = rv.cases(ctx.static, ctx.placement, ctx.routing, ctx.intent, _rule_ctx(ctx, "RET-VIA"))
    base_nets = {n for v in ctx.baseline["violations"] if v["rule"] == "RET-VIA" for n in v.get("nets", ())}
    cands: list[rv.Case] = []
    per_net: dict[str, int] = {}
    for c in found:
        per_net[c.net] = per_net.get(c.net, 0) + 1
    for c in found:
        if c.net in base_nets or c.needed != 1 or not c.returns or per_net[c.net] != 1:
            continue  # one judged via per net: pushing return vias out must not move another via's verdict
        d0, typ, _ = c.returns[0]
        if typ != "via" or d0 > c.radius or d0 == 0:
            continue
        if any(t == "pad" and d <= 8 * c.radius for d, t, _ in c.returns):
            continue  # a through-hole pin cannot be moved with a via
        cands.append(c)
    cands.sort(key=lambda c: (c.net, c.via))
    cand = pick(ctx, kind, cands[:40], variant)
    if cand is None:
        return skips(kind, variant, "no layer-changing signal via with a return via within reach")
    sig = ctx.routing.vias[cand.via]
    d0 = cand.returns[0][0]
    near = [(d, idx) for d, t, idx in cand.returns if t == "via" and d <= 8 * cand.radius]
    out: list[Result] = []
    for label, f in labels():
        dist = round(cand.radius * f)
        vias = list(ctx.routing.vias)
        # every return via within reach is pushed out along its own ray, the nearest to ``dist``
        for _d, idx in near:
            other = vias[idx]
            k = dist / d0 if d0 else 1.0
            vias[idx] = replace(
                other,
                at=(
                    round(sig.at[0] + (other.at[0] - sig.at[0]) * k),
                    round(sig.at[1] + (other.at[1] - sig.at[1]) * k),
                ),
            )
        routing = replace(ctx.routing, vias=tuple(vias))
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "RET-VIA", "SOFT", (), (), dist, cand.radius, "mm",
                routing=routing, nets=(cand.net,),
                note=f"{len(near)} return via(s) of {cand.net} pushed out, the nearest to {nm_to_mm(dist):g} mm",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- ANTIPAD-WEB


def gen_web_squeeze(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "web_squeeze"
    limit = ctx.limits.mm("ANTIPAD-WEB", "min_web_mm") or 0
    min_cov = Fraction(str(ctx.limits.get("ANTIPAD-WEB", "min_ref_coverage", 0.5)))
    if not limit:
        return skips(kind, variant, "web limit is 0")
    model = copper_of(ctx)
    plane = plane_nets(ctx)
    rctx = _rule_ctx(ctx, "ANTIPAD-WEB")
    scope = set(rc.scope_nets(ctx.static, ctx.intent, rctx, plane, _scope_mode(ctx, "ANTIPAD-WEB")))
    base_nets = {
        n for v in ctx.baseline["violations"] if v["rule"] == "ANTIPAD-WEB" for n in v.get("nets", ())
    }
    cands: list[tuple[str, int, int, int, int, int, tuple[int, int]]] = []
    for layer in range(len(model.layers)):
        if model.ref_unknown(layer, plane) or model.plane_coverage(layer, plane) < min_cov:
            continue
        holes = aw._holes(model, layer, plane)  # pyright: ignore[reportPrivateUsage]
        by_id = {h.id: h for h in holes}
        islands = model.plane_islands(layer, plane)
        for vi, via in enumerate(ctx.routing.vias):
            if via.net not in scope or via.net in base_nets or layer not in model.via_span(via):
                continue
            hole = by_id.get(model.via_id(vi))
            if hole is None or any(
                h.id != hole.id and math.hypot(h.at[0] - hole.at[0], h.at[1] - hole.at[1]) < mm_to_nm(2.5)
                for h in holes
            ):
                continue  # keep the new pair alone: no other antipad near, so no cluster forms
            for dx, dy in DIRECTIONS:
                ln = math.hypot(dx, dy)
                reach = mm_to_nm(3.0)
                tip = (round(hole.at[0] + dx / ln * reach), round(hole.at[1] + dy / ln * reach))
                first = min(
                    (t0 for isl in islands for t0, _ in segment_polygon_intervals(hole.at, tip, isl.ring)),
                    default=None,
                )
                if first is None or first <= 0:
                    continue
                w = round(first * reach)
                if w < via.size // 2 or w > mm_to_nm(2.0):
                    continue
                cands.append((via.net, vi, layer, w, round(dx / ln * 1000), round(dy / ln * 1000), (dx, dy)))
    cands.sort()
    cand = pick(ctx, kind, cands[:60], variant)
    if cand is None:
        return skips(kind, variant, "no antipad of a scope-net via in a filled plane with room beside it")
    net, vi, layer, w, ex, ey, (dx, dy) = cand
    via = ctx.routing.vias[vi]
    ln = math.hypot(dx, dy)
    uvec = (dx / ln, dy / ln)
    out: list[Result] = []
    for label, f in labels():
        target = round(limit / f)
        pitch = 2 * w + target
        b = (round(via.at[0] + uvec[0] * pitch), round(via.at[1] + uvec[1] * pitch))
        # the copper must be there: unbroken from A's antipad edge to past B's antipad
        tail = (
            round(via.at[0] + uvec[0] * (pitch + w + mm_to_nm(0.3))),
            round(via.at[1] + uvec[1] * (pitch + w + mm_to_nm(0.3))),
        )
        edge = (round(via.at[0] + uvec[0] * w), round(via.at[1] + uvec[1] * w))
        islands = model.plane_islands(layer, plane)
        covered = any(
            any(t0 == 0 and t1 == 1 for t0, t1 in segment_polygon_intervals(edge, tail, isl.ring))
            for isl in islands
        )
        crowded = any(
            h.id != model.via_id(vi) and math.hypot(h.at[0] - b[0], h.at[1] - b[1]) < 3 * w + mm_to_nm(0.5)
            for h in aw._holes(model, layer, plane)  # pyright: ignore[reportPrivateUsage]
        )
        if not covered or crowded:
            out.append(
                Skip(kind, variant, label, "the copper beside the antipad is not free for a second via")
            )
            continue
        isl = next(i for i in islands if segment_polygon_intervals(edge, tail, i.ring))
        zones = list(ctx.routing.zones)
        z = zones[isl.zone]
        filled = list(z.filled)
        fp = filled[isl.ring_index]
        ring = _keyhole(fp.polygon.pts, b, (round(uvec[0] * 1000), round(uvec[1] * 1000)), 2 * w, 2 * w)
        filled[isl.ring_index] = replace(fp, polygon=Polygon(ring))
        zones[isl.zone] = replace(z, filled=tuple(filled))
        new = Via(
            b, via.size, via.drill, via.layers, via.kind, net, stable_uuid(kind, variant, round(f * 10))
        )
        # a short piece of the net's track on the next layer crosses the web, so the web matters to a fast net
        mid = ((via.at[0] + b[0]) // 2, (via.at[1] + b[1]) // 2)
        half = mm_to_nm(1.0)
        cross = Track(
            (round(mid[0] - uvec[1] * half), round(mid[1] + uvec[0] * half)),
            (round(mid[0] + uvec[1] * half), round(mid[1] - uvec[0] * half)),
            mm_to_nm(0.15),
            model.layers[model.adjacent_layers(layer)[0]],
            net,
        )
        routing = replace(
            ctx.routing,
            zones=tuple(zones),
            vias=(*ctx.routing.vias, new),
            tracks=(*ctx.routing.tracks, cross),
        )
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "ANTIPAD-WEB", "SOFT", (), (), target, limit, "mm",
                routing=routing, nets=(net,),
                note=f"second via of {net} {nm_to_mm(pitch):g} mm from the first on {model.layers[layer]}, web {nm_to_mm(target):g} mm",
            )
        )  # fmt: skip
    return out


GENERATORS_RETURN: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "return_via_far": gen_return_via_far,
    "web_squeeze": gen_web_squeeze,
}

RULE_OF_KIND_RETURN: Final[Mapping[str, str]] = {
    "return_via_far": "RET-VIA",
    "web_squeeze": "ANTIPAD-WEB",
}
