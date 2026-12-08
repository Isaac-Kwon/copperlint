# ruff: noqa: E501
"""Known-defect generators for the analog front end rules (PROX-CRIT filter terms, SYM-DIFF, SYM-PLACE, PSU-AN-FILTER).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule that must
fire, and sweeps the magnitude against the rule's resolved limit (1.1x, 2x, 5x, plus a 0.9x control that must stay
quiet where the rule has a distance limit). These rules read approved intent entries (``filters``, ``symmetric_pairs``),
so a board with none yields skips with the reason: run the recall harness with ``--intent-dir`` to supply them.

* ``filter_far``: a part of an approved ``filters`` entry moved away from its target pin (PROX-CRIT).
* ``sym_len``: the longer leg of an approved ``symmetric_pairs`` entry lengthened by a detour (SYM-DIFF length).
* ``sym_vias``: one leg of an approved ``symmetric_pairs`` entry given two extra vias (SYM-DIFF vias).
* ``sym_offset``: the second part of a matched pair moved off the pose relation (SYM-PLACE offset).
* ``psu_bypass``: a resistor re-netted across the element of an approved ``psu_filter`` entry (PSU-AN-FILTER bypass).
* ``guard_ring_break``: a stretch cut out of a guard track that runs beside a guarded net (GUARD-RING).
* ``guard_removed``: every guard track on the layer of a guarded net deleted (GUARD-RING).
* ``guard_driver_off``: the declared driver pin of a driven guard re-netted to ground (GUARD-NET driver_off_net).
* ``hiz_intrusion``: a short track of another net laid beside a guarded net at 1/f of the clearance limit (HIZ-SPACE).
* ``sense_skew`` / ``sense_vias`` / ``sense_apart``: one leg of an approved shunt chain lengthened by a detour,
  given two vias, or displaced sideways over a stretch (SENSE-PAIR skew, vias, uncoupled).

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from types import SimpleNamespace
from typing import Final

from copperlint.core.model import BoardStatic, Track, Via
from copperlint.core.units import FULL_TURN_MDEG, mm_to_nm, nm_to_mm
from copperlint.rules.builtin import _hiz as hz
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin import diff_couple as dc
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._routed import pad_ref_of_pin
from copperlint.rules.tokens import resolve_token
from copperlint.tools import defects as D
from copperlint.tools.defects_m2 import (
    _detour,
    _ids,
    _pick_sign,
    copper_of,
    labels,
    lerp,
    net_kind,
    outer_layers,
    perp_nm,
    pick,
    seg_len,
    skips,
    stable_uuid,
    unit_nm,
    with_tracks,
)

Result = D.Result
Skip = D.Skip

_FRACTIONS: Final = (0.3, 0.7)


def _entries(ctx: D.BoardCtx, section: str) -> list[tuple[str, Mapping[str, object]]]:
    return [(str(e.get("id", f"{section}{n}")), e) for n, e in enumerate(approved(ctx.intent, section))]


# --------------------------------------------------------------------------- PROX-CRIT filter terms


def _filter_candidates(ctx: D.BoardCtx) -> list[tuple[str, int, int, int, int | None]]:
    """``(entry id, part row, target row, target pad, entry limit nm)`` of approved filter entries (one per part)."""
    st = ctx.static
    out: list[tuple[str, int, int, int, int | None]] = []
    for eid, e in _entries(ctx, "filters"):
        if e.get("kind") == "psu_filter" or not isinstance(e.get("target"), str):
            continue
        ref, _ = pad_ref_of_pin(st, ctx.intent, str(e["target"]))
        if ref is None:
            continue
        lim = e.get("max_distance_mm")
        limit = mm_to_nm(float(lim)) if isinstance(lim, (int, float)) else None
        raw = e.get("components")
        comps: list[object] = list(raw) if isinstance(raw, list) else []
        rows = [
            r for t in comps if isinstance(t, str) and (r := resolve_token(st, ctx.intent, t)) is not None
        ]
        for row in sorted(set(rows), key=lambda r: st.footprints[r].ref):
            if row != ref.fp and not bool(ctx.placement.locked[row]):
                out.append((eid, row, ref.fp, ref.pad, limit))
    return sorted(out, key=lambda t: (t[0], st.footprints[t[1]].ref))


def gen_filter_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Move a filter part away from the converter pin it serves (1.1x / 2x / 5x the filter limit, control 0.9x)."""
    kind = "filter_far"
    cands = _filter_candidates(ctx)
    if not cands:
        return skips(
            kind,
            variant,
            "no approved filters entry with a target pin and components (supply one with --intent-dir)",
        )
    chosen = pick(ctx, kind, cands, variant)
    if chosen is None:
        return skips(kind, variant, "no further filter part for this variant")
    eid, row, trow, tpad, entry_limit = chosen
    st = ctx.static
    fp, tfp = st.footprints[row], st.footprints[trow]
    limit = entry_limit or ctx.limits.mm("PROX-CRIT", "filter_max_distance_mm") or 0
    tnet = tfp.pads[tpad].net
    pads = [i for i, p in enumerate(fp.pads) if p.net == tnet and p.net is not None] or [
        i for i, p in enumerate(fp.pads) if p.net is not None
    ]
    targets = D._pad_centres(tfp, [tpad], ctx.pose(trow))
    out: list[Result] = []
    for label, f in labels():
        d = round(limit * f)
        if ctx.base_max("PROX-CRIT", fp.ref) >= nm_to_mm(d):
            out.append(Skip(kind, variant, label, "baseline already violates at or above this distance"))
            continue
        res = D._place_at_distance(ctx, [row], row, [{p: targets for p in pads}], d, ctx.rng(kind, variant))
        if res is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, dm, names = res
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "PROX-CRIT", "SOFT", (fp.ref,), (fp.ref,), dm, limit, "mm",
                placement=D._apply(ctx.placement, moves), side_effects=D._effects(names),
                note=f"{fp.ref} (filter {eid}) moved from {tfp.ref}.{tfp.pads[tpad].number}", hint_has=f"(filter {eid})",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- SYM-DIFF


def _sym_candidates(ctx: D.BoardCtx) -> list[tuple[str, str, str, int, int, list[int], list[int], int, int]]:
    """Approved symmetric entries whose two legs measure: ``(id, p, n, len p, len n, track idx p, track idx n,
    vias p, vias n)``."""
    model = copper_of(ctx)
    names = frozenset(n.name for n in ctx.static.nets)
    ids = _ids(model)
    out = []
    for eid, e in _entries(ctx, "symmetric_pairs"):
        nets = e.get("nets")
        if not isinstance(nets, list) or len(nets) != 2:
            continue
        p, n = str(nets[0]), str(nets[1])
        pair = SimpleNamespace(p=p, n=n)
        ep, en = dc.both_ends(model, pair, names)  # type: ignore[arg-type]
        if isinstance(ep, str) or isinstance(en, str) or {r.fp for r in ep.ends} != {r.fp for r in en.ends}:
            continue
        tp = [ids[x.item] for x in ep.route.pieces if x.item in ids]
        tn = [ids[x.item] for x in en.route.pieces if x.item in ids]
        if tp and tn:
            out.append((eid, p, n, ep.route.length, en.route.length, tp, tn, ep.route.vias, en.route.vias))
    return out


def _entry_limit(ctx: D.BoardCtx, eid: str, name: str) -> int:
    for i, e in _entries(ctx, "symmetric_pairs"):
        if i == eid and isinstance(e.get(name), (int, float)):
            return mm_to_nm(float(e[name]))  # type: ignore[arg-type]
    return ctx.limits.mm("SYM-DIFF", name) or 0


def gen_sym_len(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Lengthen the longer leg of an approved symmetric pair by a detour: the difference becomes 1.1x / 2x / 5x the limit."""
    kind = "sym_len"
    cands = _sym_candidates(ctx)
    if not cands:
        return skips(
            kind,
            variant,
            "no approved symmetric_pairs entry with two measurable legs (supply one with --intent-dir)",
        )
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no further symmetric pair for this variant")
    eid, p, n, lp, ln, tp, tn, _vp, _vn = cand
    limit = _entry_limit(ctx, eid, "max_length_diff_mm")
    longer, other, tracks = (p, n, tp) if lp >= ln else (n, p, tn)
    s0 = abs(lp - ln)
    ti = max(tracks, key=lambda i: seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end))
    t = ctx.routing.tracks[ti]
    partner = [
        pt
        for tr in ctx.routing.tracks
        if tr.net in dc.split_chain(other, frozenset(x.name for x in ctx.static.nets))
        for pt in (tr.start, tr.end)
    ]
    out: list[Result] = []
    for label, f in labels():
        extra = round(limit * f) - s0
        if extra <= 0:
            out.append(Skip(kind, variant, label, "the pair already is at or above this length difference"))
            continue
        off = extra // 2
        sign = _pick_sign(partner, t, 0.35, 0.65, off)
        pieces = _detour(t, 0.35, 0.65, off, sign, [stable_uuid(kind, variant, k) for k in range(4)])
        routing = with_tracks(ctx.routing, replace_index={ti: pieces})
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "SYM-DIFF", "SOFT", (), (), s0 + 2 * off, limit, "mm",
                routing=routing, nets=(), hint_has="legs differ",
                note=f"{longer} lengthened by {nm_to_mm(2 * off):g} mm in {eid} (start difference {nm_to_mm(s0):g} mm)",
            )
        )  # fmt: skip
    return out


def gen_sym_vias(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Move a stretch of one leg of an approved symmetric pair to the other outer layer between two new vias."""
    kind = "sym_vias"
    magnitude = "+2 vias"
    cands = _sym_candidates(ctx)
    if not cands:
        return [
            Skip(
                kind,
                variant,
                magnitude,
                "no approved symmetric_pairs entry with two measurable legs (supply one with --intent-dir)",
            )
        ]
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return [Skip(kind, variant, magnitude, "no further symmetric pair for this variant")]
    eid, p, n, _lp, _ln, tp, tn, vp, vn = cand
    leg, tracks, mine, theirs = (p, tp, vp, vn) if vp >= vn else (n, tn, vn, vp)
    base_diff = abs(vp - vn)
    cand_idx = [i for i in tracks if seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end) > 0]
    if not cand_idx:
        return [Skip(kind, variant, magnitude, "the leg has no track")]
    ti = max(cand_idx, key=lambda i: seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end))
    t = ctx.routing.tracks[ti]
    top, bottom = outer_layers(ctx)
    if t.layer not in (top, bottom):
        return [Skip(kind, variant, magnitude, "the longest track of the leg is on an inner layer")]
    other_layer = bottom if t.layer == top else top
    a, b = lerp(t.start, t.end, _FRACTIONS[0]), lerp(t.start, t.end, _FRACTIONS[1])
    if seg_len(a, b) < mm_to_nm(0.3):
        return [Skip(kind, variant, magnitude, "the track is too short to put a stretch on the other layer")]
    sizes = [v for v in ctx.routing.vias]
    via_size = min((v.size for v in sizes), default=mm_to_nm(0.8))
    via_drill = min((v.drill for v in sizes), default=mm_to_nm(0.4))
    net = t.net
    pieces = (
        replace(t, end=a),
        replace(t, start=a, end=b, layer=other_layer, uuid=stable_uuid(kind, variant, 1)),
        replace(t, start=b, uuid=stable_uuid(kind, variant, 2)),
    )
    vias = tuple(
        Via(pt, via_size, via_drill, (top, bottom), net=net, uuid=stable_uuid(kind, variant, 3 + k))
        for k, pt in enumerate((a, b))
    )
    routing = with_tracks(ctx.routing, replace_index={ti: pieces}, add_vias=vias)
    intended = abs(mine + 2 - theirs)
    if base_diff >= intended:
        return [Skip(kind, variant, magnitude, "baseline already has this via difference")]
    return [
        D._base_defect(
            ctx, kind, variant, magnitude, None, "SYM-DIFF", "SOFT", (), (), intended, 0, "count",
            routing=routing, hint_has="vias",
            note=f"2 vias added to {leg} in {eid} (start difference {base_diff})",
        )
    ]  # fmt: skip


# --------------------------------------------------------------------------- SYM-PLACE


def _place_candidates(ctx: D.BoardCtx) -> list[tuple[str, int, int, tuple[int, int], int]]:
    """``(entry id, part A row, part B row, first pair's (A, B) rows, limit nm)`` of the pairs whose offset the rule
    checks: every pair after the first of a translate entry (the first pair sets the relation)."""
    st = ctx.static
    out: list[tuple[str, int, int, tuple[int, int], int]] = []
    for eid, e in _entries(ctx, "symmetric_pairs"):
        pairs = e.get("parts")
        if (
            not isinstance(pairs, list)
            or len(pairs) < 2
            or str(e.get("relation", "translate")) != "translate"
        ):
            continue
        lim = e.get("max_offset_mm")
        limit = (
            mm_to_nm(float(lim))
            if isinstance(lim, (int, float))
            else (ctx.limits.mm("SYM-PLACE", "max_offset_mm") or 0)
        )
        rows = [
            (resolve_token(st, ctx.intent, str(pr[0])), resolve_token(st, ctx.intent, str(pr[1])))
            for pr in pairs
            if isinstance(pr, list) and len(pr) == 2
        ]
        first = rows[0]
        if first[0] is None or first[1] is None:
            continue
        for a, b in rows[1:]:
            if a is not None and b is not None and a != b and not bool(ctx.placement.locked[b]):
                out.append((eid, a, b, (first[0], first[1]), limit))
    return sorted(out, key=lambda t: (t[0], st.footprints[t[2]].ref))


def gen_sym_offset(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Move the second part of a matched pair so its offset from the pose relation of the entry's first pair is
    1.1x / 2x / 5x the offset limit (control 0.9x). The move accounts for the pair's own deviation."""
    kind = "sym_offset"
    cands = _place_candidates(ctx)
    if not cands:
        return skips(
            kind,
            variant,
            "no approved translate symmetric_pairs entry with a second pair of parts (supply one with --intent-dir)",
        )
    chosen = pick(ctx, kind, cands, variant)
    if chosen is None:
        return skips(kind, variant, "no further matched pair for this variant")
    eid, a, b, (a0, b0), limit = chosen
    st = ctx.static
    fa, fb = st.footprints[a], st.footprints[b]
    pl = ctx.placement
    e0 = (
        int(pl.x[b]) - int(pl.x[a]) - (int(pl.x[b0]) - int(pl.x[a0])),
        int(pl.y[b]) - int(pl.y[a]) - (int(pl.y[b0]) - int(pl.y[a0])),
    )
    out: list[Result] = []
    for label, f in labels():
        d = round(limit * f)
        if ctx.base_max("SYM-PLACE", fb.ref, 1) >= nm_to_mm(d):
            out.append(Skip(kind, variant, label, "baseline already violates at or above this offset"))
            continue
        rng = ctx.rng(kind, variant)
        phase = rng.randrange(FULL_TURN_MDEG // D.DIRECTIONS)
        options = []
        for k in range(D.DIRECTIONS):
            ux, uy = D._unit(k, D.DIRECTIONS, phase)
            ux, uy = ux / (1 << 30), uy / (1 << 30)
            dot = e0[0] * ux + e0[1] * uy
            disc = dot * dot - (e0[0] ** 2 + e0[1] ** 2) + d * d
            if disc < 0:
                continue
            t = -dot + disc**0.5
            options.append((k, D._shift(ctx, [b], (round(t * ux), round(t * uy))), d))
        best = D._best(ctx, options)
        if best is None:
            out.append(Skip(kind, variant, label, "no direction is free"))
            continue
        moves, dm, names = best
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "SYM-PLACE", "SOFT", (fa.ref, fb.ref), (fb.ref,), int(dm), limit, "mm",
                placement=D._apply(ctx.placement, moves), side_effects=D._effects(names),
                note=f"{fb.ref} moved so that its offset from {fa.ref} is {nm_to_mm(d):g} mm off the relation of the first pair ({eid})",
                hint_has="do not repeat the pose relation",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- PSU-AN-FILTER


def _donor_rows(ctx: D.BoardCtx, avoid: set[int], nets: set[str]) -> list[int]:
    st = ctx.static
    out = []
    for row, fp in enumerate(st.footprints):
        if row in avoid or bool(ctx.placement.locked[row]) or not fp.ref.startswith("R"):
            continue
        pads = [p for p in fp.pads if p.number]
        if len(pads) != 2 or any(p.net in nets for p in pads):
            continue
        out.append(row)
    return out


def gen_psu_bypass(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Join the raw and the clean rail of an approved supply filter with a second part (an unrelated resistor, re-netted)."""
    kind = "psu_bypass"
    magnitude = "1 bypass"
    st = ctx.static
    cands: list[tuple[str, str, str, int]] = []
    for eid, e in _entries(ctx, "filters"):
        if e.get("kind") != "psu_filter":
            continue
        raw, clean = str(e.get("raw_net", "")), str(e.get("clean_net", ""))
        el = resolve_token(st, ctx.intent, str(e.get("element", "")))
        if el is not None and raw in st.net_index and clean in st.net_index and raw != clean:
            cands.append((eid, raw, clean, el))
    if not cands:
        return [Skip(kind, variant, magnitude, "no approved psu_filter entry (supply one with --intent-dir)")]
    chosen = pick(ctx, kind, sorted(cands), variant)
    if chosen is None:
        return [Skip(kind, variant, magnitude, "no further supply filter for this variant")]
    eid, raw, clean, el = chosen
    donors = _donor_rows(ctx, {el}, {raw, clean})
    if not donors:
        return [Skip(kind, variant, magnitude, "no two-pad resistor to re-net as the bypass")]
    row = sorted(donors, key=lambda r: (st.footprints[r].ref, r))[variant % len(donors)]
    fp = st.footprints[row]
    pads = list(fp.pads)
    idx = [i for i, p in enumerate(pads) if p.number]
    pads[idx[0]] = replace(pads[idx[0]], net=raw)
    pads[idx[1]] = replace(pads[idx[1]], net=clean)
    fps = list(st.footprints)
    fps[row] = replace(fp, pads=tuple(pads))
    static: BoardStatic = replace(st, footprints=tuple(fps))
    return [
        D._base_defect(
            ctx, kind, variant, magnitude, None, "PSU-AN-FILTER", "SOFT", (fp.ref,), (fp.ref,), 1, 0, "count",
            static=static, nets=(raw, clean), hint_has="also joins",
            note=f"{fp.ref} re-netted across {st.footprints[el].ref} ({eid}: {raw} to {clean})",
        )
    ]  # fmt: skip


# --------------------------------------------------------------------------- guards: GUARD-RING, GUARD-NET, HIZ-SPACE


def _guard_entries(ctx: D.BoardCtx) -> list[tuple[str, str | None, list[str], Mapping[str, object]]]:
    """``(entry id, guard net or None, guarded nets on the board, entry)`` of the approved ``guards`` entries."""
    out: list[tuple[str, str | None, list[str], Mapping[str, object]]] = []
    for eid, e in _entries(ctx, "guards"):
        guarded = e.get("guarded")
        names = (
            [str(n) for n in guarded if str(n) in ctx.static.net_index] if isinstance(guarded, list) else []
        )
        g = e.get("guard")
        guard = str(g) if isinstance(g, str) and g in ctx.static.net_index else None
        if names:
            out.append((eid, guard, names, e))
    return out


def _track_dist2(a: Track, b: Track) -> float:
    from copperlint.copper import segment_segment_dist2

    return float(segment_segment_dist2(a.start, a.end, b.start, b.end))


def _ring_candidates(ctx: D.BoardCtx) -> list[tuple[str, str, str, str, int, int]]:
    """``(entry id, guard, guarded net, layer, guard track index, guarded track index)``: the guard track nearest to a
    guarded track on the same layer that covers its flank line (0.4 mm outside the edge, 0.1 mm tolerance: the rule's
    defaults); one per (entry, guarded net, layer). A ring that is not there to begin with cannot be broken."""
    trk = ctx.routing.tracks
    out: list[tuple[str, str, str, str, int, int]] = []
    line = mm_to_nm(0.4)
    tol = mm_to_nm(0.1)
    for eid, guard, nets, _e in _guard_entries(ctx):
        if guard is None:
            continue
        for net in nets:
            for layer in sorted({t.layer for t in trk if t.net == net}):
                best: tuple[float, int, int] | None = None
                for gi, gt in enumerate(trk):
                    if gt.net != guard or gt.layer != layer or seg_len(gt.start, gt.end) == 0:
                        continue
                    for ni, nt in enumerate(trk):
                        if nt.net != net or nt.layer != layer:
                            continue
                        # the guard track covers the flank line when that line (guard_gap outside the edge of the
                        # guarded track) falls inside the guard track widened by the tolerance
                        edge = _track_dist2(gt, nt) ** 0.5 - (gt.width + nt.width) / 2
                        if edge - tol <= line <= edge + gt.width + tol and (
                            best is None or (edge, gi, ni) < best
                        ):
                            best = (edge, gi, ni)
                if best is not None:
                    out.append((eid, guard, net, layer, best[1], best[2]))
    return out


def _closest_point(t: Track, other: Track) -> tuple[int, int]:
    """The point of track ``t`` nearest to the middle of ``other`` (sampled, 50 steps)."""
    mid = lerp(other.start, other.end, 0.5)
    best, pt = None, t.start
    for k in range(51):
        q = lerp(t.start, t.end, k / 50)
        d = D._dist2(q, mid)
        if best is None or d < best:
            best, pt = d, q
    return pt


def gen_guard_ring_break(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Cut a stretch of 1.1x, 2x or 5x ``max_gap_mm`` out of the guard track that runs beside a guarded net."""
    kind = "guard_ring_break"
    cands = _ring_candidates(ctx)
    if not cands:
        return skips(
            kind,
            variant,
            "no approved guards entry whose guard track covers a guarded flank (supply one with --intent-dir)",
        )
    chosen = pick(ctx, kind, cands, variant)
    if chosen is None:
        return skips(kind, variant, "no further guarded net for this variant")
    eid, guard, net, layer, gi, ni = chosen
    limit = ctx.limits.mm("GUARD-RING", "max_gap_mm") or 0
    gt = ctx.routing.tracks[gi]
    centre = _closest_point(gt, ctx.routing.tracks[ni])
    out: list[Result] = []
    for label, f in labels(D.SWEEP_FACTORS):
        cut = round(limit * f)
        half = cut // 2
        direction = unit_vec(gt.start, gt.end)
        a = (centre[0] - round(direction[0] * half), centre[1] - round(direction[1] * half))
        b = (centre[0] + round(direction[0] * half), centre[1] + round(direction[1] * half))
        pieces = [
            replace(gt, end=a) if seg_len(gt.start, a) > 0 and seg_len(gt.start, a) < seg_len(gt.start, gt.end) else None,
            replace(gt, start=b, uuid=stable_uuid(kind, variant, 1)) if seg_len(b, gt.end) > 0 and seg_len(gt.start, b) < seg_len(gt.start, gt.end) else None,
        ]  # fmt: skip
        keep = tuple(x for x in pieces if x is not None)
        routing = with_tracks(ctx.routing, replace_index={gi: keep})
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "GUARD-RING", "SOFT", (), (), None, limit, "mm",
                routing=routing, nets=(guard, net), hint_has="close the guard ring",
                note=f"{nm_to_mm(cut):g} mm cut out of a {guard} track beside {net} on {layer} ({eid})",
            )
        )  # fmt: skip
    return out


def unit_vec(a: tuple[int, int], b: tuple[int, int]) -> tuple[float, float]:
    n = seg_len(a, b)
    return (0.0, 0.0) if n == 0 else ((b[0] - a[0]) / n, (b[1] - a[1]) / n)


def gen_guard_removed(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Delete every guard track on the layer of a guarded net (the guard net lost its copper there)."""
    kind = "guard_removed"
    magnitude = "layer cleared"
    cands = sorted({(eid, guard, net, layer) for eid, guard, net, layer, _g, _n in _ring_candidates(ctx)})
    if not cands:
        return [
            Skip(
                kind,
                variant,
                magnitude,
                "no approved guards entry whose guard track covers a guarded flank (supply one with --intent-dir)",
            )
        ]
    chosen = pick(ctx, kind, cands, variant)
    if chosen is None:
        return [Skip(kind, variant, magnitude, "no further guarded net for this variant")]
    eid, guard, net, layer = chosen
    gone = {i for i, t in enumerate(ctx.routing.tracks) if t.net == guard and t.layer == layer}
    routing = with_tracks(ctx.routing, replace_index={i: () for i in gone})
    return [
        D._base_defect(
            ctx, kind, variant, magnitude, None, "GUARD-RING", "SOFT", (), (), None, 0, "mm",
            routing=routing, nets=(guard, net), hint_has="close the guard ring",
            note=f"{len(gone)} {guard} tracks deleted on {layer} ({eid})",
        )
    ]  # fmt: skip


def gen_guard_driver_off(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Re-net the declared driver pin of a driven guard to a ground net: the buffer no longer reaches its guard."""
    kind = "guard_driver_off"
    magnitude = "driver off"
    st = ctx.static
    grounds = sorted(str(n["name"]) for n in ctx.facts.get("nets", ()) if n.get("kind") == "ground")
    base_off = {v["id"] for v in ctx.baseline["violations"] if v["rule"] == "GUARD-NET"}
    cands: list[tuple[str, str, int, int, str]] = []
    resolver = px.Resolver(st, ctx.intent)
    for eid, guard, _nets, e in _guard_entries(ctx):
        drivers = e.get("drivers")
        if guard is None or e.get("drive") != "driven" or not isinstance(drivers, list):
            continue
        for tok in drivers:
            ref, number = px.split_pin(str(tok))
            row = resolver.row_of_token(ref)
            pad = None if row is None else px.pad_by_token(st.footprints[row], number)
            if row is None or pad is None or bool(ctx.placement.locked[row]) or not grounds:
                continue
            cands.append((eid, guard, row, pad, str(tok)))
    if not cands:
        return [
            Skip(
                kind,
                variant,
                magnitude,
                "no approved driven guard with a resolvable driver pin (supply one with --intent-dir)",
            )
        ]
    chosen = pick(ctx, kind, sorted(cands), variant)
    if chosen is None:
        return [Skip(kind, variant, magnitude, "no further driven guard for this variant")]
    eid, guard, row, pad, tok = chosen
    if any(str(i).split("|")[0].endswith(eid) for i in base_off):
        return [Skip(kind, variant, magnitude, "the baseline already reports this guard's driver")]
    fp = st.footprints[row]
    pads = list(fp.pads)
    pads[pad] = replace(pads[pad], net=grounds[0])
    fps = list(st.footprints)
    fps[row] = replace(fp, pads=tuple(pads))
    static: BoardStatic = replace(st, footprints=tuple(fps))
    return [
        D._base_defect(
            ctx, kind, variant, magnitude, None, "GUARD-NET", "SOFT", (), (fp.ref,), 1, 0, "count",
            static=static, nets=(guard,), hint_has=f"{tok} is not on",
            note=f"{tok} re-netted to {grounds[0]} ({eid})",
        )
    ]  # fmt: skip


def _closest_gap(ctx: D.BoardCtx, net: str, layer: str, new: Track) -> int:
    """Smallest edge gap between the new track and all copper (tracks, vias, pads) of ``net`` on ``layer``."""
    from copperlint.copper import Capsule

    model = copper_of(ctx)
    li = model.layers.index(layer)
    cap = Capsule(new.start, new.end, new.width)
    return min((hz.gap(cap, s) for s in hz.net_shapes(model, net, li)), default=10**12)


def gen_hiz_intrusion(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Lay a one millimetre track of another net beside a guarded track at ``limit / f`` clearance (1.1x, 2x, 5x;
    control 0.9x leaves it at ``limit / 0.9``)."""
    kind = "hiz_intrusion"
    trk = ctx.routing.tracks
    base = {
        (v["nets"][0], v["nets"][1], v["hint"].split(" on ")[1].split(" (")[0]): float(v["measured"])
        for v in ctx.baseline["violations"]
        if v["rule"] == "HIZ-SPACE"
    }
    cands: list[tuple[str, str, str, int, str, int]] = []
    for eid, guard, nets, e in _guard_entries(ctx):
        ign = e.get("ignore_nets")
        skip = {*nets, *(str(x) for x in (ign if isinstance(ign, list) else ()))}
        if guard:
            skip.add(guard)
        intruders = [n for n in sorted(str(k["name"]) for k in ctx.facts.get("nets", ())) if n not in skip]
        intruders.sort(key=lambda n: (net_kind(ctx, n) != "ground", n))
        if not intruders:
            continue
        for net in nets:
            for ti, t in enumerate(trk):
                if t.net == net and seg_len(t.start, t.end) >= mm_to_nm(1.0):
                    cands.append((eid, net, t.layer, ti, intruders[0], 0))
    if not cands:
        return skips(
            kind,
            variant,
            "no approved guards entry with a guarded track of 1 mm or more (supply one with --intent-dir)",
        )
    chosen = pick(ctx, kind, cands, variant)
    if chosen is None:
        return skips(kind, variant, "no further guarded track for this variant")
    eid, net, layer, ti, other, _ = chosen
    entry = {e_id: e for e_id, _g, _n, e in _guard_entries(ctx)}[eid]
    raw = entry.get("min_clearance_mm")
    limit = (
        mm_to_nm(float(raw))
        if isinstance(raw, (int, float))
        else (ctx.limits.mm("HIZ-SPACE", "min_clearance_mm") or 0)
    )
    t = trk[ti]
    width = t.width
    mid = lerp(t.start, t.end, 0.5)
    half = unit_nm(t.start, t.end, mm_to_nm(0.5))
    out: list[Result] = []
    for label, f in labels():
        c = round(limit / f)
        if base.get((net, other, layer), base.get((other, net, layer), 1e18)) <= nm_to_mm(c):
            out.append(Skip(kind, variant, label, "baseline already is that close"))
            continue
        off = perp_nm(t.start, t.end, t.width // 2 + width // 2 + c)
        a = (mid[0] - half[0] + off[0], mid[1] - half[1] + off[1])
        b = (mid[0] + half[0] + off[0], mid[1] + half[1] + off[1])
        new = Track(a, b, width, layer, other, stable_uuid(kind, variant, 1))
        if _closest_gap(ctx, net, layer, new) < c - 1000:
            out.append(
                Skip(
                    kind,
                    variant,
                    label,
                    "the track would be closer than intended to other copper of the guarded net",
                )
            )
            continue
        routing = with_tracks(ctx.routing, add=[new])
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "HIZ-SPACE", "SOFT", (), (), c, limit, "mm",
                routing=routing, nets=(net, other), hint_has="put a guard between",
                note=f"a 1 mm {other} track {nm_to_mm(c):g} mm beside {net} on {layer} ({eid})",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- SENSE-PAIR


def _sense_candidates(
    ctx: D.BoardCtx,
) -> list[tuple[str, str, str, int, int, list[int], list[int], int, int]]:
    """Approved shunt chains whose two legs measure: ``(id, p, n, len p, len n, track idx p, track idx n, vias p, vias n)``."""
    model = copper_of(ctx)
    names = frozenset(n.name for n in ctx.static.nets)
    ids = _ids(model)
    res = px.Resolver(ctx.static, ctx.intent)
    out = []
    for eid, e in _entries(ctx, "sensor_chains"):
        if e.get("kind") != "shunt":
            continue
        p, n = str(e.get("p", "")), str(e.get("n", ""))
        a = res.row_of_token(str(e["shunt"])) if e.get("shunt") is not None else None
        b = res.row_of_token(str(e["amp"])) if e.get("amp") is not None else None
        if a is not None and b is not None and a != b:
            ep, en = dc.end_between(model, p, n, names, (a, b))
        else:
            ep, en = dc.both_ends(model, SimpleNamespace(p=p, n=n), names)  # type: ignore[arg-type]
        if isinstance(ep, str) or isinstance(en, str) or {r.fp for r in ep.ends} != {r.fp for r in en.ends}:
            continue
        tp = [ids[x.item] for x in ep.route.pieces if x.item in ids]
        tn = [ids[x.item] for x in en.route.pieces if x.item in ids]
        if tp and tn:
            out.append((eid, p, n, ep.route.length, en.route.length, tp, tn, ep.route.vias, en.route.vias))
    return out


def _sense_limit(ctx: D.BoardCtx, eid: str, name: str) -> int:
    for i, e in _entries(ctx, "sensor_chains"):
        if i == eid and isinstance(e.get(name), (int, float)):
            return mm_to_nm(float(e[name]))  # type: ignore[arg-type]
    return ctx.limits.mm("SENSE-PAIR", name) or 0


def gen_sense_skew(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Lengthen the longer sense leg by a detour: the length difference becomes 1.1x / 2x / 5x ``max_skew_mm``."""
    kind = "sense_skew"
    cands = _sense_candidates(ctx)
    if not cands:
        return skips(
            kind,
            variant,
            "no approved sensor_chains entry with two measurable legs (supply one with --intent-dir)",
        )
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no further sense chain for this variant")
    eid, p, n, lp, ln, tp, tn, _vp, _vn = cand
    limit = _sense_limit(ctx, eid, "max_skew_mm")
    other, tracks = (n, tp) if lp >= ln else (p, tn)
    s0 = abs(lp - ln)
    ti = max(tracks, key=lambda i: seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end))
    t = ctx.routing.tracks[ti]
    names = frozenset(x.name for x in ctx.static.nets)
    partner = [
        pt for tr in ctx.routing.tracks if tr.net in dc.split_chain(other, names) for pt in (tr.start, tr.end)
    ]
    out: list[Result] = []
    for label, f in labels():
        extra = round(limit * f) - s0
        if extra <= 0:
            out.append(Skip(kind, variant, label, "the chain already is at or above this skew"))
            continue
        off = extra // 2
        sign = _pick_sign(partner, t, 0.35, 0.65, off)
        pieces = _detour(t, 0.35, 0.65, off, sign, [stable_uuid(kind, variant, k) for k in range(4)])
        routing = with_tracks(ctx.routing, replace_index={ti: pieces})
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "SENSE-PAIR", "SOFT", (), (), s0 + 2 * off, limit, "mm",
                routing=routing, nets=(p, n), hint_has="differ by",
                note=f"one leg of {eid} lengthened by {nm_to_mm(2 * off):g} mm (start difference {nm_to_mm(s0):g} mm)",
            )
        )  # fmt: skip
    return out


def gen_sense_vias(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Move a stretch of one sense leg to the other outer layer between two new vias (+2 vias on the pair)."""
    kind = "sense_vias"
    magnitude = "+2 vias"
    cands = _sense_candidates(ctx)
    if not cands:
        return [
            Skip(
                kind,
                variant,
                magnitude,
                "no approved sensor_chains entry with two measurable legs (supply one with --intent-dir)",
            )
        ]
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return [Skip(kind, variant, magnitude, "no further sense chain for this variant")]
    eid, p, n, _lp, _ln, tp, tn, vp, vn = cand
    tracks = tp if len(tp) >= len(tn) else tn
    cand_idx = [i for i in tracks if seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end) > 0]
    if not cand_idx:
        return [Skip(kind, variant, magnitude, "the leg has no track")]
    ti = max(cand_idx, key=lambda i: seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end))
    t = ctx.routing.tracks[ti]
    top, bottom = outer_layers(ctx)
    if t.layer not in (top, bottom):
        return [Skip(kind, variant, magnitude, "the longest track of the leg is on an inner layer")]
    other_layer = bottom if t.layer == top else top
    a, b = lerp(t.start, t.end, _FRACTIONS[0]), lerp(t.start, t.end, _FRACTIONS[1])
    if seg_len(a, b) < mm_to_nm(0.3):
        return [Skip(kind, variant, magnitude, "the track is too short to put a stretch on the other layer")]
    via_size = min((v.size for v in ctx.routing.vias), default=mm_to_nm(0.8))
    via_drill = min((v.drill for v in ctx.routing.vias), default=mm_to_nm(0.4))
    pieces = (
        replace(t, end=a),
        replace(t, start=a, end=b, layer=other_layer, uuid=stable_uuid(kind, variant, 1)),
        replace(t, start=b, uuid=stable_uuid(kind, variant, 2)),
    )
    vias = tuple(
        Via(pt, via_size, via_drill, (top, bottom), net=t.net, uuid=stable_uuid(kind, variant, 3 + k))
        for k, pt in enumerate((a, b))
    )
    routing = with_tracks(ctx.routing, replace_index={ti: pieces}, add_vias=vias)
    return [
        D._base_defect(
            ctx, kind, variant, magnitude, None, "SENSE-PAIR", "SOFT", (), (), vp + vn + 2, 0, "count",
            routing=routing, nets=(p, n), hint_has="via",
            note=f"2 vias added to a leg of {eid} (start total {vp + vn})",
        )
    ]  # fmt: skip


def gen_sense_apart(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Displace a stretch of one sense leg sideways, away from the other: the stretch is 1.1x / 2x / 5x ``max_uncoupled_mm``
    long (control 0.9x)."""
    kind = "sense_apart"
    cands = _sense_candidates(ctx)
    if not cands:
        return skips(
            kind,
            variant,
            "no approved sensor_chains entry with two measurable legs (supply one with --intent-dir)",
        )
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no further sense chain for this variant")
    eid, p, n, _lp, _ln, tp, tn, _vp, _vn = cand
    limit = _sense_limit(ctx, eid, "max_uncoupled_mm")
    longest = max(
        (i for i in [*tp, *tn]), key=lambda i: seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end)
    )
    t = ctx.routing.tracks[longest]
    other = n if longest in tp else p
    names = frozenset(x.name for x in ctx.static.nets)
    partner = [
        pt for tr in ctx.routing.tracks if tr.net in dc.split_chain(other, names) for pt in (tr.start, tr.end)
    ]
    base_unc = max(
        (
            float(v["measured"])
            for v in ctx.baseline["violations"]
            if v["rule"] == "SENSE-PAIR"
            and set((p, n)) <= set(v.get("nets", ()))
            and "run apart" in str(v.get("hint", ""))
        ),
        default=0.0,
    )
    length = seg_len(t.start, t.end)
    off = mm_to_nm(1.0)
    out: list[Result] = []
    for label, f in labels():
        stretch = round(limit * f)
        if stretch + mm_to_nm(0.2) > length * 0.8:
            out.append(Skip(kind, variant, label, "the longest sense track is too short for this stretch"))
            continue
        if base_unc >= nm_to_mm(stretch):
            out.append(Skip(kind, variant, label, "baseline already has this much uncoupled copper"))
            continue
        a_frac = 0.1
        b_frac = a_frac + stretch / length
        sign = _pick_sign(partner, t, a_frac, b_frac, off)
        pieces = _detour(t, a_frac, b_frac, off, sign, [stable_uuid(kind, variant, k) for k in range(4)])
        routing = with_tracks(ctx.routing, replace_index={longest: pieces})
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "SENSE-PAIR", "SOFT", (), (), stretch, limit, "mm",
                routing=routing, nets=(p, n), hint_has="run apart",
                note=f"a {nm_to_mm(stretch):g} mm stretch of a leg of {eid} moved {nm_to_mm(off):g} mm sideways",
            )
        )  # fmt: skip
    return out


GENERATORS_AFE: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "filter_far": gen_filter_far,
    "sym_len": gen_sym_len,
    "sym_vias": gen_sym_vias,
    "sym_offset": gen_sym_offset,
    "psu_bypass": gen_psu_bypass,
    "guard_ring_break": gen_guard_ring_break,
    "guard_removed": gen_guard_removed,
    "guard_driver_off": gen_guard_driver_off,
    "hiz_intrusion": gen_hiz_intrusion,
    "sense_skew": gen_sense_skew,
    "sense_vias": gen_sense_vias,
    "sense_apart": gen_sense_apart,
}

RULE_OF_KIND_AFE: Final[Mapping[str, str]] = {
    "filter_far": "PROX-CRIT",
    "sym_len": "SYM-DIFF",
    "sym_vias": "SYM-DIFF",
    "sym_offset": "SYM-PLACE",
    "psu_bypass": "PSU-AN-FILTER",
    "guard_ring_break": "GUARD-RING",
    "guard_removed": "GUARD-RING",
    "guard_driver_off": "GUARD-NET",
    "hiz_intrusion": "HIZ-SPACE",
    "sense_skew": "SENSE-PAIR",
    "sense_vias": "SENSE-PAIR",
    "sense_apart": "SENSE-PAIR",
}
