# ruff: noqa: E501
"""Known-defect generators for the guard stitching, under-trace and box-guard checks (GUARD-VIA, HIZ-UNDER,
GUARD-RING styles).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule
that must fire, and sweeps the magnitude against the rule's resolved limit where the rule has a length limit
(1.1x, 2x, 5x, plus a 0.9x control that must stay quiet). The rules read approved ``guards`` entries, so a
board with none yields skips with the reason: run the recall harness with ``--intent-dir`` to supply them.

* ``guard_via_removed``: every guard via near a guarded net deleted, so the stitching between the guard layers
  is gone (GUARD-VIA stitch);
* ``guard_pad_open``: the guard copper (tracks, vias) near a guarded IC pad deleted (GUARD-VIA pad_unguarded);
* ``hiz_under_track``: a track of another net laid under a guarded track on the next layer, its covered length
  1.1x / 2x / 5x ``max_under_mm`` (HIZ-UNDER);
* ``guard_fence_gap``: the guard vias near a guarded net deleted while the entry declares ``style: fence``
  (GUARD-RING fence). The entry is added to a copy of the intent for the reference lint, so only a net whose
  fence is complete to begin with is used.

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any, Final

from copperlint.copper import Capsule
from copperlint.core.model import Track
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.builtin import _hiz as hz
from copperlint.rules.builtin import guard_via as gv
from copperlint.tools import defects as D
from copperlint.tools.defects_afe import _guard_entries
from copperlint.tools.defects_m2 import (
    copper_of,
    labels,
    lerp,
    net_kind,
    pick,
    seg_len,
    skips,
    stable_uuid,
    unit_nm,
)

Result = D.Result
Skip = D.Skip
CONTROL_FACTOR: Final = D.CONTROL_FACTOR


def _limit(ctx: D.BoardCtx, rule: str, name: str, entry: Mapping[str, Any], fallback_mm: float) -> int:
    raw = entry.get(name)
    if isinstance(raw, (int, float)):
        return mm_to_nm(float(raw))
    return ctx.limits.mm(rule, name) or mm_to_nm(fallback_mm)


def _near_vias(ctx: D.BoardCtx, guard: str, net: str, reach: int) -> list[int]:
    """Indices of the guard vias within ``reach`` of copper of ``net``."""
    model = copper_of(ctx)
    out: list[int] = []
    for vi in model.net_vias(guard):
        v = model.routing.vias[vi]
        disc = Capsule(v.at, v.at, v.size)
        for layer in model.via_span(v):
            if any(
                hz.gap(disc, s) <= reach
                for s in hz.net_shapes(model, net, layer, hz.grow((*v.at, *v.at), reach + v.size))
            ):
                out.append(vi)
                break
    return sorted(out)


def _without_vias(ctx: D.BoardCtx, drop: list[int]) -> Any:
    keep = set(drop)
    return replace(ctx.routing, vias=tuple(v for i, v in enumerate(ctx.routing.vias) if i not in keep))


def gen_guard_via_removed(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "guard_via_removed"
    magnitude = "vias cleared"
    model = copper_of(ctx)
    cands: list[tuple[str, str, str]] = []
    for eid, guard, nets, e in _guard_entries(ctx):
        if guard is None:
            continue
        reach = _limit(ctx, "GUARD-VIA", "reach_mm", e, 5.0)
        pitch = _limit(ctx, "GUARD-VIA", "stitch_pitch_mm", e, 5.0)
        limit = _limit(ctx, "GUARD-VIA", "max_unstitched_mm", e, 2.0)
        for net in nets:
            if gv._guard_layers(model, net, guard, reach) < 2:
                continue
            res = gv._unstitched(model, net, guard, reach, pitch)
            # a net that is bare already is used too: removing its vias must make the finding worse
            if res is None or res[1] <= limit or not _near_vias(ctx, guard, net, reach):
                continue
            cands.append((eid, guard, net))
    if not cands:
        return [
            Skip(
                kind,
                variant,
                magnitude,
                "no approved guards entry whose guard is stitched to a guarded net (supply one with --intent-dir)",
            )
        ]
    chosen = pick(ctx, kind, sorted(cands), variant)
    if chosen is None:
        return [Skip(kind, variant, magnitude, "no further guarded net for this variant")]
    eid, guard, net = chosen
    entry = {i: e for i, _g, _n, e in _guard_entries(ctx)}[eid]
    reach = _limit(ctx, "GUARD-VIA", "reach_mm", entry, 5.0)
    drop = _near_vias(ctx, guard, net, reach)
    limit = _limit(ctx, "GUARD-VIA", "max_unstitched_mm", entry, 2.0)
    return [
        D._base_defect(
            ctx, kind, variant, magnitude, None, "GUARD-VIA", "SOFT", (), (), None, limit, "mm",
            routing=_without_vias(ctx, drop), nets=(net, guard), hint_has="stitch the guard layers",
            note=f"{len(drop)} {guard} vias within {nm_to_mm(reach):g} mm of {net} deleted ({eid})",
        )
    ]  # fmt: skip


def gen_guard_pad_open(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "guard_pad_open"
    magnitude = "guard copper cleared"
    model = copper_of(ctx)
    st = ctx.static
    quiet = {
        (v["nets"][0], tuple(v.get("pins", ())))
        for v in ctx.baseline["violations"]
        if v["rule"] == "GUARD-VIA"
    }
    cands: list[tuple[str, str, str, int, int]] = []
    for eid, guard, nets, e in _guard_entries(ctx):
        if guard is None:
            continue
        reach = _limit(ctx, "GUARD-VIA", "pad_reach_mm", e, 1.5)
        for net in nets:
            for ref in model.net_pads(net):
                fp = st.footprints[ref.fp]
                if len(fp.pads) < gv.MIN_IC_PADS or (net, (f"{fp.ref}.{fp.pads[ref.pad].number}",)) in quiet:
                    continue
                pc = model.pad(ref)
                near = [
                    s
                    for layer in pc.layers
                    for s in hz.net_shapes(model, guard, layer, hz.grow(pc.ring.bbox, reach))
                    if hz.gap(pc.ring, s) <= reach
                ]
                # only tracks and vias can be deleted: a guard pad or pour piece in reach stays, so the pad cannot be opened
                if near and all(isinstance(s, Capsule) for s in near):
                    cands.append((eid, guard, net, ref.fp, ref.pad))
    if not cands:
        return [
            Skip(
                kind,
                variant,
                magnitude,
                "no guarded IC pad with deletable guard copper beside it (supply an approved guards entry with --intent-dir)",
            )
        ]
    chosen = pick(ctx, kind, sorted(cands), variant)
    if chosen is None:
        return [Skip(kind, variant, magnitude, "no further guarded pad for this variant")]
    eid, guard, net, row, pad = chosen
    entry = {i: e for i, _g, _n, e in _guard_entries(ctx)}[eid]
    reach = _limit(ctx, "GUARD-VIA", "pad_reach_mm", entry, 1.5)
    pc = model.pad(type(model.net_pads(net)[0])(row, pad))
    drop_t = {
        i
        for i, t in enumerate(ctx.routing.tracks)
        if t.net == guard and hz.gap(Capsule(t.start, t.end, t.width), pc.ring) <= reach
    }
    drop_v = [
        i
        for i, v in enumerate(ctx.routing.vias)
        if v.net == guard and hz.gap(Capsule(v.at, v.at, v.size), pc.ring) <= reach
    ]
    routing = replace(
        _without_vias(ctx, drop_v),
        tracks=tuple(t for i, t in enumerate(ctx.routing.tracks) if i not in drop_t),
    )
    fp = st.footprints[row]
    return [
        D._base_defect(
            ctx, kind, variant, magnitude, None, "GUARD-VIA", "SOFT", (fp.ref,), (), None, reach, "mm",
            routing=routing, nets=(net, guard), hint_has=f"pin {fp.ref}.{fp.pads[pad].number} ",
            note=f"{len(drop_t)} tracks and {len(drop_v)} vias of {guard} within {nm_to_mm(reach):g} mm of {fp.ref}.{fp.pads[pad].number} deleted ({eid})",
        )
    ]  # fmt: skip


def gen_hiz_under_track(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Lay a track of another net exactly under a guarded track on the next layer; the covered length (the track plus
    the half width of both tracks at each end) becomes ``f`` times ``max_under_mm``."""
    kind = "hiz_under_track"
    model = copper_of(ctx)
    trk = ctx.routing.tracks
    base = {
        (v["nets"][0], v["nets"][1]): float(v["measured"])
        for v in ctx.baseline["violations"]
        if v["rule"] == "HIZ-UNDER"
    }
    cands: list[tuple[str, str, int, int, str]] = []
    for eid, guard, nets, e in _guard_entries(ctx):
        ign = e.get("ignore_nets")
        skip = {*nets, *(str(x) for x in (ign if isinstance(ign, list) else ()))}
        if guard:
            skip.add(guard)
        intruders = sorted(
            (str(k["name"]) for k in ctx.facts.get("nets", ()) if str(k["name"]) not in skip),
            key=lambda n: (net_kind(ctx, n) != "ground", n),
        )
        if not intruders:
            continue
        for net in nets:
            for ti, t in enumerate(trk):
                layer = model.layer_of(t.layer)
                if t.net != net or layer is None or seg_len(t.start, t.end) < mm_to_nm(2.0):
                    continue
                box = hz.grow(
                    (
                        min(t.start[0], t.end[0]),
                        min(t.start[1], t.end[1]),
                        max(t.start[0], t.end[0]),
                        max(t.start[1], t.end[1]),
                    ),
                    mm_to_nm(1.0),
                )
                for adj in model.adjacent_layers(layer):
                    for other in intruders:
                        # an intruder with copper near the track already would add to a baseline coverage
                        if not model.copper_shapes(other, adj, box) and not any(
                            adj in model.pad(r).layers and model.pad(r).ring.box_hits(*box)
                            for r in model.net_pads(other)
                        ):
                            cands.append((eid, net, ti, adj, other))
                            break
    if not cands:
        return skips(
            kind,
            variant,
            "no approved guards entry with a guarded track of 2 mm or more (supply one with --intent-dir)",
        )
    chosen = pick(ctx, kind, sorted(cands), variant)
    if chosen is None:
        return skips(kind, variant, "no further guarded track for this variant")
    eid, net, ti, adj, other = chosen
    entry = {i: e for i, _g, _n, e in _guard_entries(ctx)}[eid]
    limit = _limit(ctx, "HIZ-UNDER", "max_under_mm", entry, 0.5)
    t = trk[ti]
    aname = model.layers[adj]
    out: list[Result] = []
    for label, f in labels():
        want = round(limit * f)
        length = want - 2 * t.width  # the round caps of both tracks add half a width at each end
        room = seg_len(t.start, t.end)
        if length <= 0 or length > room:
            out.append(Skip(kind, variant, label, "the guarded track is too short for this magnitude"))
            continue
        if base.get((net, other), 0.0) >= want:
            out.append(Skip(kind, variant, label, "baseline already is that long"))
            continue
        mid = lerp(t.start, t.end, 0.5)
        half = unit_nm(t.start, t.end, length // 2)
        new = Track(
            (mid[0] - half[0], mid[1] - half[1]),
            (mid[0] + half[0], mid[1] + half[1]),
            t.width,
            aname,
            other,
            stable_uuid(kind, variant, 1),
        )
        routing = replace(ctx.routing, tracks=(*trk, new))
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "HIZ-UNDER", "SOFT", (), (), want, limit, "mm",
                routing=routing, nets=(net, other), hint_has="clear that copper from under the trace",
                note=f"a {nm_to_mm(length):g} mm {other} track under {net} on {aname} ({eid})",
            )
        )  # fmt: skip
    return out


def gen_guard_fence_gap(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "guard_fence_gap"
    magnitude = "fence cleared"
    cands: list[tuple[str, str, str]] = []
    for eid, guard, nets, e in _guard_entries(ctx):
        if guard is not None and e.get("style") in (None, "hug"):
            cands.extend((eid, guard, n) for n in nets)
    if not cands:
        return [
            Skip(
                kind,
                variant,
                magnitude,
                "no approved guards entry with a guard net (supply one with --intent-dir)",
            )
        ]
    if ctx.ruleset is None:
        return [Skip(kind, variant, magnitude, "no ruleset to lint the reference with")]
    for eid, guard, net in [pick(ctx, kind, sorted(cands), variant), *sorted(cands)]:
        intent: dict[str, Any] = {k: v for k, v in ctx.intent.items()}
        intent["guards"] = [
            {**e, "style": "fence"} if str(e.get("id")) == eid else e for e in ctx.intent.get("guards") or []
        ]
        body = D.lint_state(ctx.static, ctx.placement, ctx.routing, intent, ctx.facts, ctx.ruleset)
        if any(
            v["rule"] == "GUARD-RING" and v["id"].split("|")[0] and net in v.get("nets", ())
            for v in body["violations"]
        ):
            continue
        entry = next(e for e in intent["guards"] if str(e.get("id")) == eid)
        reach = _limit(ctx, "GUARD-RING", "reach_mm", entry, 5.0)
        drop = _near_vias(ctx, guard, net, reach)
        if not drop:
            continue
        return [
            D._base_defect(
                ctx, kind, variant, magnitude, None, "GUARD-RING", "SOFT", (), (), None, _limit(ctx, "GUARD-RING", "max_gap_mm", entry, 0.5), "mm",
                routing=_without_vias(ctx, drop), intent=intent, reference_intent=intent, nets=(guard, net),
                hint_has="close the guard ring", note=f"{len(drop)} {guard} vias near {net} deleted under style fence ({eid})",
            )
        ]  # fmt: skip
    return [
        Skip(kind, variant, magnitude, "no guarded net with a complete via fence on the unmodified board")
    ]


GENERATORS_GUARD_NEXT: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "guard_via_removed": gen_guard_via_removed,
    "guard_pad_open": gen_guard_pad_open,
    "hiz_under_track": gen_hiz_under_track,
    "guard_fence_gap": gen_guard_fence_gap,
}

RULE_OF_KIND_GUARD_NEXT: Final[Mapping[str, str]] = {
    "guard_via_removed": "GUARD-VIA",
    "guard_pad_open": "GUARD-VIA",
    "hiz_under_track": "HIZ-UNDER",
    "guard_fence_gap": "GUARD-RING",
}
