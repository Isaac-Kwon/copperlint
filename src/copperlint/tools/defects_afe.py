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

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from types import SimpleNamespace
from typing import Final

from copperlint.core.model import BoardStatic, Via
from copperlint.core.units import FULL_TURN_MDEG, mm_to_nm, nm_to_mm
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
    outer_layers,
    pick,
    seg_len,
    skips,
    stable_uuid,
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


GENERATORS_AFE: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "filter_far": gen_filter_far,
    "sym_len": gen_sym_len,
    "sym_vias": gen_sym_vias,
    "sym_offset": gen_sym_offset,
    "psu_bypass": gen_psu_bypass,
}

RULE_OF_KIND_AFE: Final[Mapping[str, str]] = {
    "filter_far": "PROX-CRIT",
    "sym_len": "SYM-DIFF",
    "sym_vias": "SYM-DIFF",
    "sym_offset": "SYM-PLACE",
    "psu_bypass": "PSU-AN-FILTER",
}
