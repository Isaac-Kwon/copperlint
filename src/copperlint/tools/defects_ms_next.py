# ruff: noqa: E501
"""Known-defect generators for the converter-interface placement rules (ACNET-CHECK, MS-OUT-DAMP,
MS-INPUT-CHAIN, MS-IC-ORIENT).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule
that must fire, and sweeps the magnitude against the rule's resolved limit (1.1x, 2x, 5x, plus a 0.9x control
that must stay quiet). The rules read approved intent entries, so a board with none yields skips with the
reason: run the recall harness with ``--intent-dir`` to supply them.

* ``acnet_far``: the coupling capacitor of an approved ``ac_couplings`` entry is moved away from its end pin
  (the entry gets ``max_dist_mm`` 5 so that the rule judges the position) (ACNET-CHECK);
* ``outdamp_far``: the series resistor of a converter digital pin is moved away from the pin (the pin is
  declared in ``output_pins`` of the copy of the entry) (MS-OUT-DAMP);
* ``chain_far``: the filter or driver stage next to the converter pin of an approved ``analog_channels``
  entry is moved away from the pin (MS-INPUT-CHAIN);
* ``intref_cap_far``: the bypass capacitor of an approved internal-reference ``references`` entry is moved away from
  the converter's reference output pin (REF-TOPO);
* ``refstress_near``: the reference part of an approved ``references`` entry is moved toward a connector (else a
  mounting hole) until it is 0.9x / 0.5x / 0.2x of the clearance the generated copy of the entry asks for
  (``STRESS_DIST_MM``, a test value, not a rule default), control 1.1x (REF-STRESS);
* ``decap_displaced``: a decoupling capacitor whose IC the netlist decides (its rail feeds one IC, or its sheet
  holds one of the rail's ICs) is moved away from that IC, with the netlist mode switched on in the copy of the
  intent (PROX-DECAP-HOME);
* ``orient_turn``: a converter is turned about its origin until the angle between its pin axis and the region
  axis is 1.1x / 2x / 5x the limit (capped at 180 degrees), control 0.9x (MS-IC-ORIENT).

The routing rules MS-CLK-ADC and CLK-FANOUT and the netlist rule MS-SUPPLY-SPLIT have no generator here: an
injection needs a re-routed clock path or a changed net, which the model copy cannot express without a
second router; they are covered by their metamorphic unit tests.

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from copperlint.core.model import Placement
from copperlint.core.units import nm_to_mm
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _pose_terms as pt
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._routed import pad_ref_of_pin
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.tokens import resolve_token
from copperlint.tools import defects as D
from copperlint.tools.defects_m2 import net_kind, pick

STRESS_DIST_MM: Final = 10.0
"""Clearance the generated ``references`` entry asks for in the ``refstress_near`` test; the rule has no default."""
Result = D.Result
Skip = D.Skip
ACNET_DIST_MM: Final = 5.0
"""Value the generated ``ac_couplings`` entry gives ``max_dist_mm`` (the rule judges the position only when it is given)."""


def _sweep(ctx: D.BoardCtx, rule: str, param: str, fallback_mm: float) -> list[tuple[str, int, float | None]]:
    return D._sweep_mm(ctx.limits, rule, (param,), (), control=True) or [
        (m, round(fallback_mm * 1e6 * f), f)
        for m, f in ((f"0.9x{D.CONTROL_SUFFIX}", 0.9), ("1.1x", 1.1), ("2x", 2.0), ("5x", 5.0))
    ]


def _skips(kind: str, variant: int, why: str, sweep: Sequence[tuple[str, int, float | None]]) -> list[Result]:
    return [Skip(kind, variant, m, why) for m, _, _ in sweep]


def _with_fields(ctx: D.BoardCtx, section: str, eid: str, fields: Mapping[str, Any]) -> dict[str, Any]:
    intent: dict[str, Any] = {k: v for k, v in ctx.intent.items()}
    intent[section] = [
        {**e, **fields} if str(e.get("id")) == eid else e for e in (ctx.intent.get(section) or [])
    ]
    return intent


def _choose(
    ctx: D.BoardCtx,
    kind: str,
    variant: int,
    rule: str,
    cands: Sequence[Any],
    make: Callable[[Any], tuple[Mapping[str, Any], str]],
) -> tuple[Any, Mapping[str, Any]] | None:
    """The candidate for ``variant`` whose entry, added to the unmodified board, leaves ``rule`` quiet on the
    part that will move (otherwise the reference lint already holds the violation and nothing is injected)."""
    first = pick(ctx, kind, cands, variant)
    if first is None:
        return None
    for cand in [first, *(c for c in cands if c is not first)]:
        intent, ref = make(cand)
        if ctx.ruleset is None:  # no run ruleset (unit contexts): nothing to test the candidate against
            return cand, intent
        body = D.lint_state(ctx.static, ctx.placement, ctx.routing, intent, ctx.facts, ctx.ruleset)
        if not any(v["rule"] == rule and ref in v["refs"] for v in body["violations"]):
            return cand, intent
    return None


def _signal_pads(ctx: D.BoardCtx, row: int) -> list[int]:
    kinds = {n["name"]: n["kind"] for n in ctx.facts.get("nets", ())}
    return [
        i
        for i, p in enumerate(ctx.static.footprints[row].pads)
        if p.net is not None and kinds.get(p.net) not in ("ground", "power")
    ]


def _move_part(
    ctx: D.BoardCtx,
    kind: str,
    variant: int,
    rule: str,
    row: int,
    target_row: int,
    target_pad: int | Sequence[int],
    sweep: Sequence[tuple[str, int, float | None]],
    limit: int,
    intent: Mapping[str, Any],
    note: str,
    hint_has: str = "",
    ordered: bool = True,
    check_base: bool = True,
    any_pad: bool = False,
    pads: list[int] | None = None,
) -> list[Result]:
    """Move part ``row`` away from the target pad at each sweep distance. ``pads`` (default the part's signal
    pads) are the pads whose distance to the target is set."""
    fp = ctx.static.footprints[row]
    if pads is None:
        pads = [i for i, p in enumerate(fp.pads) if p.net is not None] if any_pad else _signal_pads(ctx, row)
    if not pads or bool(ctx.placement.locked[row]):
        return _skips(kind, variant, f"{fp.ref} is locked or has no signal pad", sweep)
    targets = D._pad_centres(
        ctx.static.footprints[target_row],
        [target_pad] if isinstance(target_pad, int) else list(target_pad),
        ctx.pose(target_row),
    )
    out: list[Result] = []
    for label, d, factor in sweep:
        if check_base and ctx.base_max(rule, fp.ref) >= nm_to_mm(d):
            out.append(Skip(kind, variant, label, "baseline already violates at or above this distance"))
            continue
        res = D._place_at_distance(ctx, [row], row, [{p: targets for p in pads}], d, ctx.rng(kind, variant))
        if res is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, dm, names = res
        out.append(
            D._base_defect(
                ctx, kind, variant, label, factor, rule, "SOFT", (fp.ref,), (fp.ref,), dm, limit, "mm",
                placement=D._apply(ctx.placement, moves), side_effects=D._effects(names), intent=intent,
                reference_intent=intent, note=note, ordered=ordered, hint_has=hint_has,
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- ACNET-CHECK


def gen_acnet_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "acnet_far"
    sweep = _sweep(ctx, "ACNET-CHECK", "max_dist_mm", ACNET_DIST_MM)
    cands: list[tuple[str, int, int, int]] = []
    quiet = ctx.base_refs("ACNET-CHECK")
    for n, e in enumerate(approved(ctx.intent, "ac_couplings")):
        eid = str(e.get("id", f"ac{n}"))
        cap = resolve_token(ctx.static, ctx.intent, str(e.get("cap", "")))
        end, _ = (
            pad_ref_of_pin(ctx.static, ctx.intent, str(e["end_pin"])) if e.get("end_pin") else (None, None)
        )
        if cap is None or end is None or ctx.static.footprints[cap].ref in quiet:
            continue
        cands.append((eid, cap, end.fp, end.pad))
    if not cands:
        return _skips(kind, variant, "no approved ac_couplings entry (supply one with --intent-dir)", sweep)
    got = _choose(
        ctx, kind, variant, "ACNET-CHECK", sorted(cands),
        lambda c: (_with_fields(ctx, "ac_couplings", c[0], {"max_dist_mm": ACNET_DIST_MM}), ctx.static.footprints[c[1]].ref),
    )  # fmt: skip
    if got is None:
        return _skips(kind, variant, "no coupling whose entry is quiet on the unmodified board", sweep)
    (eid, cap, erow, epad), intent = got
    return _move_part(
        ctx, kind, variant, "ACNET-CHECK", cap, erow, epad, sweep, round(ACNET_DIST_MM * 1e6), intent,
        f"coupling capacitor of {eid} moved from its end pin", hint_has="coupling capacitor",
    )  # fmt: skip


# --------------------------------------------------------------------------- MS-OUT-DAMP


def _series_resistor(ctx: D.BoardCtx, row: int, pad: int) -> int | None:
    st = ctx.static
    net = st.footprints[row].pads[pad].net
    if net is None:
        return None
    found: list[int] = []
    for r, fp in enumerate(st.footprints):
        if r == row or not re.match(r"^R[A-Za-z]*\d", fp.ref):
            continue
        nets = [p.net for p in fp.pads if p.net is not None]
        if len(fp.pads) == 2 and len(set(nets)) == 2 and net in nets:
            other = next(n for n in nets if n != net)
            if net_kind(ctx, other) not in (
                "ground",
                "power",
            ):  # a pull-up or pull-down is no series resistor
                found.append(r)
    return found[0] if len(found) == 1 else None


def gen_outdamp_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "outdamp_far"
    sweep = _sweep(ctx, "MS-OUT-DAMP", "max_dist_mm", 3.0)
    limit = ctx.limits.mm("MS-OUT-DAMP", "max_dist_mm") or round(3.0 * 1e6)
    cands: list[tuple[str, int, int, int, str]] = []
    quiet = ctx.base_refs("MS-OUT-DAMP")
    for n, e in enumerate(approved(ctx.intent, "data_converters")):
        eid = str(e.get("id", f"converter{n}"))
        for tok in e.get("digital_pins") or []:
            ref, _ = pad_ref_of_pin(ctx.static, ctx.intent, str(tok))
            if ref is None:
                continue
            r = _series_resistor(ctx, ref.fp, ref.pad)
            if (
                r is not None
                and ctx.static.footprints[r].ref not in quiet
                and ctx.static.footprints[ref.fp].ref not in quiet
            ):
                cands.append((eid, r, ref.fp, ref.pad, str(tok)))
    if not cands:
        return _skips(
            kind,
            variant,
            "no converter digital pin with a single series resistor (supply intent with --intent-dir)",
            sweep,
        )
    got = _choose(
        ctx, kind, variant, "MS-OUT-DAMP", sorted(cands),
        lambda c: (_with_fields(ctx, "data_converters", c[0], {"output_pins": [c[4]]}), ctx.static.footprints[c[1]].ref),
    )  # fmt: skip
    if got is None:
        return _skips(kind, variant, "no output pin whose resistor is quiet on the unmodified board", sweep)
    (eid, r, prow, ppad, tok), intent = got
    return _move_part(
        ctx, kind, variant, "MS-OUT-DAMP", r, prow, ppad, sweep, limit, intent,
        f"series resistor of {tok} ({eid}) moved from the pin", hint_has=tok,
    )  # fmt: skip


# --------------------------------------------------------------------------- REF-TOPO (internal reference)


def _cap_on_net(ctx: D.BoardCtx, net: str, skip: int, listed: Sequence[int]) -> int | None:
    """The one capacitor of the entry's ``caps`` (or the only capacitor) with a pad on ``net``."""
    rows = [
        r
        for r, fp in enumerate(ctx.static.footprints)
        if r != skip
        and re.match(r"^C[A-Za-z]*\d", fp.ref)
        and any(p.net == net for p in fp.pads)
        and (not listed or r in listed)
    ]
    return rows[0] if len(rows) == 1 else None


def gen_intref_cap_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "intref_cap_far"
    sweep = _sweep(ctx, "REF-TOPO", "max_internal_cap_mm", 2.54)
    limit = ctx.limits.mm("REF-TOPO", "max_internal_cap_mm") or round(2.54 * 1e6)
    cands: list[tuple[str, int, int, int]] = []
    quiet = ctx.base_refs("REF-TOPO")
    for n, e in enumerate(approved(ctx.intent, "references")):
        eid = str(e.get("id", f"reference{n}"))
        if e.get("internal") is not True or not e.get("output_pin"):
            continue
        out, _ = pad_ref_of_pin(ctx.static, ctx.intent, str(e["output_pin"]))
        if out is None:
            continue
        net = ctx.static.footprints[out.fp].pads[out.pad].net
        listed = [
            r for t in e.get("caps") or [] if (r := resolve_token(ctx.static, ctx.intent, str(t))) is not None
        ]
        cap = _cap_on_net(ctx, net, out.fp, listed) if net is not None else None
        if cap is not None and ctx.static.footprints[cap].ref not in quiet:
            cands.append((eid, cap, out.fp, out.pad))
    if not cands:
        return _skips(
            kind,
            variant,
            "no approved internal-reference references entry with one capacitor (supply one with --intent-dir)",
            sweep,
        )
    got = _choose(
        ctx, kind, variant, "REF-TOPO", sorted(cands), lambda c: (ctx.intent, ctx.static.footprints[c[1]].ref)
    )  # fmt: skip
    if got is None:
        return _skips(kind, variant, "no reference capacitor that is quiet on the unmodified board", sweep)
    (eid, cap, orow, opad), _ = got
    return _move_part(
        ctx, kind, variant, "REF-TOPO", cap, orow, opad, sweep, limit, ctx.intent,
        f"bypass capacitor of the internal reference {eid} moved from its pin", hint_has="from",
    )  # fmt: skip


# --------------------------------------------------------------------------- REF-STRESS


def gen_refstress_near(ctx: D.BoardCtx, variant: int) -> list[Result]:
    from copperlint.rules.builtin import ref_stress as rs

    kind = "refstress_near"
    limit = round(STRESS_DIST_MM * 1e6)
    factors = (("1.1x control", 1.1), ("0.9x", 0.9), ("0.5x", 0.5), ("0.2x", 0.2))
    sweep = [(m, round(limit * f), f) for m, f in factors]
    roles = {str(c.get("id")): str(c.get("role", "")) for c in ctx.facts.get("components", ())}
    st = ctx.static
    quiet = ctx.base_refs("REF-STRESS")
    targets: list[tuple[str, int]] = [
        ("min_connector_mm", r)
        for r, fp in enumerate(st.footprints)
        if roles.get(fp.key) == "connector" and fp.pads
    ] + [
        ("min_hole_mm", r)
        for r in rs._hole_rows(st, {fp.key: roles.get(fp.key, "") for fp in st.footprints})
        if st.footprints[r].pads
    ]
    cands: list[tuple[str, int, str, int]] = []
    for n, e in enumerate(approved(ctx.intent, "references")):
        eid = str(e.get("id", f"reference{n}"))
        row = resolve_token(st, ctx.intent, str(e.get("part", "")))
        if row is None or e.get("internal") is True or st.footprints[row].ref in quiet:
            continue
        for field, trow in targets:
            if trow != row:
                cands.append((eid, row, field, trow))
                break
    if not cands:
        return _skips(
            kind,
            variant,
            "no approved references entry with a connector or mounting hole on the board (supply one with --intent-dir)",
            sweep,
        )
    got = _choose(
        ctx, kind, variant, "REF-STRESS", sorted(cands),
        lambda c: (_with_fields(ctx, "references", c[0], {c[2]: STRESS_DIST_MM}), st.footprints[c[1]].ref),
    )  # fmt: skip
    if got is None:
        return _skips(kind, variant, "no reference whose entry is quiet on the unmodified board", sweep)
    (eid, row, field, trow), intent = got
    return _move_part(
        ctx, kind, variant, "REF-STRESS", row, trow, 0, sweep, limit, intent,
        f"reference of {eid} moved toward {st.footprints[trow].ref} ({field} {STRESS_DIST_MM:g} mm is a test value)",
        hint_has="asks for", check_base=False, any_pad=True,
    )  # fmt: skip


# --------------------------------------------------------------------------- MS-INPUT-CHAIN


def gen_chain_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "chain_far"
    sweep = _sweep(ctx, "MS-INPUT-CHAIN", "max_filter_mm", 5.0)
    limit = ctx.limits.mm("MS-INPUT-CHAIN", "max_filter_mm") or round(5.0 * 1e6)
    cands: list[tuple[str, int, int, int]] = []
    quiet = ctx.base_refs("MS-INPUT-CHAIN")
    for n, e in enumerate(approved(ctx.intent, "analog_channels")):
        eid = str(e.get("id", f"channel{n}"))
        stages = [s for s in (e.get("stages") or []) if isinstance(s, Mapping)]
        if (
            len(stages) < 2
            or stages[-1].get("role") != "converter"
            or stages[-2].get("role") not in ("filter", "driver")
        ):
            continue
        parts = stages[-2].get("parts") or []
        conv, _ = pad_ref_of_pin(ctx.static, ctx.intent, str(stages[-1].get("pin")))
        row = resolve_token(ctx.static, ctx.intent, str(parts[0])) if len(parts) == 1 else None
        if row is None or conv is None or ctx.static.footprints[row].ref in quiet:
            continue
        cands.append((eid, row, conv.fp, conv.pad))
    if not cands:
        return _skips(
            kind,
            variant,
            "no approved analog_channels entry with a filter or driver stage next to the converter (supply one with --intent-dir)",
            sweep,
        )
    got = _choose(
        ctx, kind, variant, "MS-INPUT-CHAIN", sorted(cands), lambda c: (ctx.intent, ctx.static.footprints[c[1]].ref)
    )  # fmt: skip
    if got is None:
        return _skips(kind, variant, "no channel whose filter stage is quiet on the unmodified board", sweep)
    (eid, row, crow, cpad), _ = got
    return _move_part(
        ctx, kind, variant, "MS-INPUT-CHAIN", row, crow, cpad, sweep, limit, ctx.intent,
        f"filter stage of {eid} moved from the converter pin", hint_has="stage is", ordered=False,
    )  # fmt: skip


# --------------------------------------------------------------------------- MS-IC-ORIENT


def gen_orient_turn(ctx: D.BoardCtx, variant: int) -> list[Result]:
    from copperlint.rules.builtin import ms_ic_orient as oi

    kind = "orient_turn"
    limit_deg = ctx.limits.get("MS-IC-ORIENT", "max_angle_deg")
    limit = float(limit_deg) if limit_deg is not None else 45.0
    factors = [(m, f) for m, f in ((f"0.9x{D.CONTROL_SUFFIX}", 0.9), ("1.1x", 1.1), ("2x", 2.0), ("5x", 5.0))]
    sweep = [(m, round(limit * f * 1000), f) for m, f in factors]
    rctx = RuleContext("MS-IC-ORIENT", 1.0, {}, facts=ctx.facts, params={})
    all_items = oi._items(ctx.static, ctx.intent, rctx)
    quiet = ctx.base_refs("MS-IC-ORIENT")
    items = [
        it
        for it in all_items
        if ctx.static.footprints[it.row].ref not in quiet and not bool(ctx.placement.locked[it.row])
    ]
    if all_items and not items:
        return _skips(kind, variant, "every judged converter already violates, or is locked", sweep)
    if not items:
        return _skips(
            kind,
            variant,
            "no approved converter with analog and digital pins and both an analog and a digital partition (supply intent with --intent-dir)",
            sweep,
        )
    it = pick(ctx, kind, sorted(items, key=lambda i: i.cid), variant)
    if it is None:
        return _skips(kind, variant, "no further converter for this variant", sweep)
    base = poses(ctx.placement)
    fp = ctx.static.footprints[it.row]
    x, y, rot, side = base[it.row]
    out: list[Result] = []
    for label, target, factor in sweep:
        want = min(target, 180_000)
        best: tuple[int, int] | None = None
        for step in range(0, 360_000, 500):
            turned = pt.PoseOf(base, {it.row: (x, y, (rot + step) % 360_000, side)})
            angle, _, _ = oi._measure(ctx.static, it, turned)
            if angle < 0:
                continue
            err = abs(angle - want)
            if best is None or err < best[0]:
                best = (err, step)
        if best is None or best[0] > 1500:
            out.append(Skip(kind, variant, label, "no turn of the converter reaches this angle"))
            continue
        step = best[1]
        pl = ctx.placement
        rotv = pl.rot.copy()
        rotv[it.row] = (rot + step) % 360_000
        placement = Placement(
            x=pl.x.copy(), y=pl.y.copy(), rot=rotv, side=pl.side.copy(), locked=pl.locked, outline=pl.outline
        )
        got, _, _ = oi._measure(ctx.static, it, pt.PoseOf(poses(placement)))
        out.append(
            D._base_defect(
                ctx, kind, variant, label, factor, "MS-IC-ORIENT", "SOFT", (fp.ref,), (fp.ref,), got, round(limit * 1000), "deg",
                placement=placement, note=f"{fp.ref} turned by {step / 1000:g} degrees ({it.cid})", ordered=True,
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- PROX-DECAP-HOME


def _home_intent(ctx: D.BoardCtx) -> dict[str, Any]:
    """The intent with the netlist mode of PROX-DECAP-HOME approved (board level parameter)."""
    rules: dict[str, Any] = {k: v for k, v in (ctx.intent.get("rules") or {}).items()}
    rules["PROX-DECAP-HOME"] = {
        "params": {"homes": "netlist"},
        "provenance": {"by": "human", "evidence": "recall generator"},
        "status": "approved",
    }
    return {**ctx.intent, "rules": rules}


def gen_decap_displaced(ctx: D.BoardCtx, variant: int) -> list[Result]:
    from copperlint.rules.builtin import _decap_home as dh
    from copperlint.rules.builtin import _prox as px

    kind = "decap_displaced"
    sweep = _sweep(ctx, "PROX-DECAP-HOME", "max_distance_mm", 6.0)
    limit = ctx.limits.mm("PROX-DECAP-HOME", "max_distance_mm") or round(6.0 * 1e6)
    intent = _home_intent(ctx)
    homes, _, _ = dh.derive_homes(ctx.static, intent, ctx.facts, netlist=True)
    cands = [h for h in homes if not bool(ctx.placement.locked[h.cap])]
    if not cands:
        return _skips(kind, variant, "no decoupling capacitor whose IC the netlist decides", sweep)
    # the capacitors with no other IC, connector or filter part on the rail first: nothing can excuse them
    cands.sort(key=lambda h: (len(h.others), ctx.static.footprints[h.cap].ref))
    got = _choose(
        ctx, kind, variant, "PROX-DECAP-HOME", cands, lambda h: (intent, ctx.static.footprints[h.cap].ref)
    )
    if got is None:
        return _skips(kind, variant, "no capacitor that is quiet on the unmodified board", sweep)
    home, intent = got
    cap_fp = ctx.static.footprints[home.cap]
    return _move_part(
        ctx, kind, variant, "PROX-DECAP-HOME", home.cap, home.ic, home.pads[0], sweep, limit, intent,
        f"{cap_fp.ref} moved from {ctx.static.footprints[home.ic].ref} ({home.source})",
        hint_has=ctx.static.footprints[home.ic].ref, pads=list(px.pads_on_net(cap_fp, home.net)[:1]),
    )  # fmt: skip


GENERATORS_MS_NEXT: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "acnet_far": gen_acnet_far,
    "outdamp_far": gen_outdamp_far,
    "chain_far": gen_chain_far,
    "orient_turn": gen_orient_turn,
    "intref_cap_far": gen_intref_cap_far,
    "refstress_near": gen_refstress_near,
    "decap_displaced": gen_decap_displaced,
}

RULE_OF_KIND_MS_NEXT: Final[Mapping[str, str]] = {
    "acnet_far": "ACNET-CHECK",
    "outdamp_far": "MS-OUT-DAMP",
    "chain_far": "MS-INPUT-CHAIN",
    "orient_turn": "MS-IC-ORIENT",
    "intref_cap_far": "REF-TOPO",
    "refstress_near": "REF-STRESS",
    "decap_displaced": "PROX-DECAP-HOME",
}
