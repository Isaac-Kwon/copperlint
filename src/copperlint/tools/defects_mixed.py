# ruff: noqa: E501
"""Known-defect generators for the mixed-signal rules (REF-TOPO, STAR-TIE, AN-DIG-UNDER).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule
that must fire, and sweeps the magnitude against the rule's resolved limit (1.1x, 2x, 5x, plus a 0.9x
control that must stay quiet; AN-DIG-UNDER has a limit of 0, so it sweeps absolute lengths). These rules
read approved intent entries (``references``, ``ground_domains``, ``data_converters``), so a board with none
yields skips with the reason: run the recall harness with ``--intent-dir`` to supply them.

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Final

from copperlint.core.model import Track
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._routed import pad_ref_of_pin
from copperlint.rules.tokens import resolve_token
from copperlint.tools import defects as D
from copperlint.tools.defects_m2 import pick, stable_uuid, with_entries, with_tracks

Result = D.Result
Skip = D.Skip
ABSOLUTE_UNDER_MM: Final = (0.5, 1.5, 4.0)
"""Lengths of digital copper laid under a converter (the rule's limit is 0, so the sweep is absolute)."""


def _sweep(ctx: D.BoardCtx, rule: str, param: str) -> list[tuple[str, int, float | None]]:
    return D._sweep_mm(ctx.limits, rule, (param,), (), control=True)


def _no_entries(
    kind: str, variant: int, what: str, sweep: Sequence[tuple[str, int, float | None]]
) -> list[Result]:
    return [
        Skip(kind, variant, m, f"no approved {what} entry in the intent (supply one with --intent-dir)")
        for m, _, _ in sweep
    ]


# --------------------------------------------------------------------------- REF-TOPO


def _reference_loads(ctx: D.BoardCtx) -> list[tuple[str, int, int, list[tuple[int, int]]]]:
    """``(entry id, load part row, load pad, [(cap row, cap pad on the net)])`` of approved references."""
    out: list[tuple[str, int, int, list[tuple[int, int]]]] = []
    st = ctx.static
    for n, e in enumerate(approved(ctx.intent, "references")):
        eid = str(e.get("id", f"reference{n}"))
        declared = {resolve_token(st, ctx.intent, str(t)) for t in (e.get("caps") or [])} - {None}
        for tok in e.get("load_pins") or []:
            ref, _ = pad_ref_of_pin(st, ctx.intent, str(tok))
            if ref is None:
                continue
            net = st.footprints[ref.fp].pads[ref.pad].net
            if net is None:
                continue
            caps = [
                (row, i)
                for row, fp in enumerate(st.footprints)
                if row != ref.fp and fp.ref.startswith("C") and (not declared or row in declared)
                for i, p in enumerate(fp.pads)
                if p.net == net
            ]
            if caps and not any(bool(ctx.placement.locked[r]) for r, _ in caps):
                out.append((eid, ref.fp, ref.pad, caps))
    return sorted(out, key=lambda t: (t[0], st.footprints[t[1]].ref, t[2]))


def gen_ref_cap_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Move the capacitors of a converter reference pin away from it (1.1x / 2x / 5x ``max_load_cap_mm``)."""
    kind = "ref_cap_far"
    sweep = _sweep(ctx, "REF-TOPO", "max_load_cap_mm")
    limit = ctx.limits.mm("REF-TOPO", "max_load_cap_mm") or 0
    cands = _reference_loads(ctx)
    if not cands:
        return _no_entries(kind, variant, "references", sweep)
    chosen = pick(ctx, kind, cands, variant)
    if chosen is None:
        return [Skip(kind, variant, m, "no further reference load for this variant") for m, _, _ in sweep]
    eid, lrow, lpad, caps = chosen
    st = ctx.static
    lfp = st.footprints[lrow]
    targets = D._pad_centres(lfp, [lpad], ctx.pose(lrow))
    moving = sorted({r for r, _ in caps})
    anchor = min(moving, key=lambda r: st.footprints[r].ref)
    pads = [i for r, i in caps if r == anchor]
    out: list[Result] = []
    for label, d, factor in sweep:
        pin_text = f"{lfp.ref}.{lfp.pads[lpad].number}"
        base_term = max(
            (
                float(v["measured"])
                for v in ctx.baseline["violations"]
                if v["rule"] == "REF-TOPO" and pin_text in str(v.get("hint", ""))
            ),
            default=0.0,
        )  # the load term only: the output-capacitor term of the same cap is another finding
        if base_term >= nm_to_mm(d):
            out.append(Skip(kind, variant, label, "baseline already violates at or above this distance"))
            continue
        res = D._place_at_distance(
            ctx, moving, anchor, [{p: targets for p in pads}], d, ctx.rng(kind, variant)
        )
        if res is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, dm, names = res
        cap_refs = [st.footprints[r].ref for r in moving]
        out.append(
            D._base_defect(
                ctx, kind, variant, label, factor, "REF-TOPO", "SOFT", (), cap_refs, dm, limit, "mm",
                placement=D._apply(ctx.placement, moves), side_effects=D._effects(names),
                note=f"{', '.join(cap_refs)} moved from reference pin {lfp.ref}.{lfp.pads[lpad].number} ({eid})",
                hint_has=f"{lfp.ref}.{lfp.pads[lpad].number}",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- STAR-TIE


def _tie_candidates(ctx: D.BoardCtx) -> list[tuple[str, int, int]]:
    """``(entry id, bridge part row, star part row)`` of approved ground domains with one bridge part and a star point."""
    st = ctx.static
    out: list[tuple[str, int, int]] = []
    for n, e in enumerate(approved(ctx.intent, "ground_domains")):
        parts = [resolve_token(st, ctx.intent, str(t)) for t in (e.get("bridge") or {}).get("parts", [])]
        star = e.get("star_point")
        if len(parts) != 1 or parts[0] is None or not isinstance(star, str):
            continue
        ref, _ = pad_ref_of_pin(st, ctx.intent, star)
        srow = ref.fp if ref is not None else resolve_token(st, ctx.intent, star)
        if srow is None or srow == parts[0] or bool(ctx.placement.locked[parts[0]]):
            continue
        out.append((str(e.get("id", f"domain{n}")), parts[0], srow))
    return out


def gen_tie_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Move the ground bridge part away from the star point (1.1x / 2x / 5x ``max_tie_dist_mm``)."""
    kind = "tie_far"
    sweep = _sweep(ctx, "STAR-TIE", "max_tie_dist_mm")
    limit = ctx.limits.mm("STAR-TIE", "max_tie_dist_mm") or 0
    cands = _tie_candidates(ctx)
    if not cands:
        return _no_entries(kind, variant, "ground_domains with one bridge part and a star point", sweep)
    chosen = pick(ctx, kind, cands, variant)
    if chosen is None:
        return [Skip(kind, variant, m, "no further bridge part for this variant") for m, _, _ in sweep]
    eid, trow, srow = chosen
    st = ctx.static
    tfp, sfp = st.footprints[trow], st.footprints[srow]
    star_pads = [i for i, p in enumerate(sfp.pads) if p.net is not None]
    targets = D._pad_centres(sfp, star_pads, ctx.pose(srow))
    tie_pads = [i for i, p in enumerate(tfp.pads) if p.net is not None]
    out: list[Result] = []
    for label, d, factor in sweep:
        if ctx.base_max("STAR-TIE", tfp.ref) >= nm_to_mm(d):
            out.append(Skip(kind, variant, label, "baseline already violates at or above this distance"))
            continue
        res = D._place_at_distance(
            ctx, [trow], trow, [{p: targets for p in tie_pads}], d, ctx.rng(kind, variant)
        )
        if res is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, dm, names = res
        out.append(
            D._base_defect(
                ctx, kind, variant, label, factor, "STAR-TIE", "SOFT", (tfp.ref,), (tfp.ref,), dm, limit, "mm",
                placement=D._apply(ctx.placement, moves), side_effects=D._effects(names),
                note=f"{tfp.ref} (bridge of {eid}) moved from its star point {sfp.ref}", hint_has="star point",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- AN-DIG-UNDER


def gen_dig_under(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Lay a track of another digital net (declared a clock class in memory) across the middle of a converter
    (0.5 / 1.5 / 4 mm). A converter's own digital nets are not measured (they must reach its pads)."""
    kind = "dig_under"
    names = [(f"{a:g}mm", mm_to_nm(a), None) for a in ABSOLUTE_UNDER_MM]
    st = ctx.static
    rows: list[tuple[str, int]] = []
    for n, e in enumerate(approved(ctx.intent, "data_converters")):
        row = resolve_token(st, ctx.intent, str(e.get("part", "")))
        if row is not None and not bool(ctx.placement.locked[row]):
            rows.append((str(e.get("id", f"converter{n}")), row))
    rows.sort()
    if not rows:
        return _no_entries(kind, variant, "data_converters", names)
    eid, row = rows[variant % len(rows)] if variant < len(rows) else rows[0]
    fp = st.footprints[row]
    own = {p.net for p in fp.pads if p.net}
    victims = {
        st.footprints[r.fp].pads[r.pad].net
        for e in approved(ctx.intent, "data_converters")
        for k in ("analog_pins", "reference_pins")
        for t in e.get(k) or []
        if (r := pad_ref_of_pin(st, ctx.intent, str(t))[0]) is not None
    }
    kinds = {str(x["name"]): str(x["kind"]) for x in ctx.facts.get("nets", ())}
    parts_of: dict[str, set[int]] = {}
    for r, f in enumerate(st.footprints):
        for p in f.pads:
            if p.net:
                parts_of.setdefault(p.net, set()).add(r)
    cands = sorted(
        n for n, ps in parts_of.items()
        if kinds.get(n) == "signal" and n not in own and n not in victims and len(ps) >= 2 and row not in ps
    )  # fmt: skip
    if not cands:
        return [Skip(kind, variant, m, "no foreign signal net to lay under the part") for m, _, _ in names]
    net = pick(ctx, kind, cands, variant)
    if net is None:
        return [Skip(kind, variant, m, "no further foreign net for this variant") for m, _, _ in names]
    intent = with_entries(
        ctx, "net_classes", [{"id": f"under_clock_{variant}", "nets": [net], "kind": "clock"}]
    )
    box = D._bbox_of(D._polys_at(fp, ctx.pose(row)))
    if box is None:
        return [Skip(kind, variant, m, "the converter has no courtyard") for m, _, _ in names]
    cx, cy = D._centre(box)
    layer = "B.Cu" if ctx.pose(row)[3] else "F.Cu"
    base_len = ctx.base_max("AN-DIG-UNDER", fp.ref)
    out: list[Result] = []
    for label, length, _ in names:
        if base_len >= nm_to_mm(length):
            out.append(
                Skip(kind, variant, label, "baseline already has this much digital copper under the part")
            )
            continue
        a = (cx - length // 2, cy)
        b = (cx + length - length // 2, cy)
        tr = Track(a, b, mm_to_nm(0.2), layer, net, stable_uuid(kind, variant, 1))
        routing = with_tracks(ctx.routing, add=(tr,))
        out.append(
            D._base_defect(
                ctx, kind, variant, label, None, "AN-DIG-UNDER", "SOFT", (fp.ref,), (fp.ref,), length, 0, "mm",
                routing=routing, intent=intent, reference_intent=intent, nets=(net,),
                note=f"{nm_to_mm(length):g} mm of {net} under {fp.ref} ({eid})",
            )
        )  # fmt: skip
    return out


GENERATORS_MIXED: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "ref_cap_far": gen_ref_cap_far,
    "tie_far": gen_tie_far,
    "dig_under": gen_dig_under,
}

RULE_OF_KIND_MIXED: Final[Mapping[str, str]] = {
    "ref_cap_far": "REF-TOPO",
    "tie_far": "STAR-TIE",
    "dig_under": "AN-DIG-UNDER",
}
