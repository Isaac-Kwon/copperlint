# ruff: noqa: E501
"""Known-defect generators for the converter supply placement rules (PWR-CIN-ORDER, PWR-FB-NODE).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule
that must fire, and sweeps the magnitude against the rule's resolved limit (1.1x, 2x, 5x, plus a 0.9x control
that must stay quiet). The rules read approved ``regulators`` entries, so a board with none yields skips with
the reason: run the recall harness with ``--intent-dir`` to supply them.

* ``cin_far``: the smallest input capacitor of an approved ``regulators`` entry is moved away from the
  input pin until it sits 1.1x / 2x / 5x the tolerance farther out than the nearest larger input capacitor
  (control 0.9x) (PWR-CIN-ORDER);
* ``fbnode_far``: the feedback divider resistor with one pad on the feedback net is moved away from the
  IC feedback pin until it sits 1.1x / 2x / 5x the spread limit away (control 0.9x) (PWR-FB-NODE).

The routed measures (PWR-FB-ROUTE, the copper and pour kinds of PWR-FB-NODE) and the loop-kind limits of
LOOP-AREA have no generator here: an injection needs a re-routed trace, which the model copy cannot express
without a second router; they are covered by their unit tests.

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from copperlint.core.units import nm_to_mm
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _pose_terms as pt
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin import pwr_cin_order as co
from copperlint.rules.builtin._soft_common import poses
from copperlint.tools import defects as D
from copperlint.tools.defects_m2 import labels, pick, skips

Result = D.Result
Skip = D.Skip


def _quiet_ref(ctx: D.BoardCtx, rule: str, ref: str, position: int) -> bool:
    return ctx.base_max(rule, ref, position) == 0.0 and not any(
        v["rule"] == rule and ref in v["refs"] for v in ctx.baseline["violations"]
    )


def _move_to(
    ctx: D.BoardCtx,
    kind: str,
    variant: int,
    rule: str,
    row: int,
    pads: Sequence[int],
    targets: Sequence[Any],
    sweep: Sequence[tuple[str, float, int]],
    limit: int,
    ref_in_finding: str,
    note: str,
    ordered: bool,
    base_nm: int,
) -> list[Result]:
    """Move part ``row`` so that its pads ``pads`` are ``base_nm + distance`` from ``targets``, per sweep entry
    ``(label, factor, distance)``; the achieved excess over ``base_nm`` is the defect's intended magnitude."""
    fp = ctx.static.footprints[row]
    out: list[Result] = []
    if bool(ctx.placement.locked[row]):
        return skips(kind, variant, f"{fp.ref} is locked", [m for m, _, _ in sweep])
    for label, factor, extra in sweep:
        res = D._place_at_distance(
            ctx, [row], row, [{p: targets for p in pads}], base_nm + extra, ctx.rng(kind, variant)
        )
        if res is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, dm, names = res
        out.append(
            D._base_defect(
                ctx, kind, variant, label, factor, rule, "SOFT", (ref_in_finding,), (fp.ref, ref_in_finding),
                dm - base_nm, limit, "mm", placement=D._apply(ctx.placement, moves),
                side_effects=D._effects(names), note=note, ordered=ordered,
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- PWR-CIN-ORDER


def gen_cin_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "cin_far"
    rctx = RuleContext(co.RULE_ID, 1.0, {}, facts=ctx.facts, params={})
    items = co._items(ctx.static, ctx.intent, rctx)
    names = [m for m, _ in labels()]
    if not items:
        return skips(
            kind,
            variant,
            "no approved regulators entry with an input net and two readable input capacitors (supply one with --intent-dir)",
            names,
        )
    po = pt.PoseOf(poses(ctx.placement))
    cands = [
        it
        for it in items
        if _quiet_ref(ctx, co.RULE_ID, ctx.static.footprints[it.small.row].ref, 0)
        and not bool(ctx.placement.locked[it.small.row])
    ]
    if not cands:
        return skips(kind, variant, "every small input capacitor is already out of order or locked", names)
    it = pick(ctx, kind, sorted(cands, key=lambda i: (i.entry, i.small.row)), variant)
    if it is None:
        return skips(kind, variant, "no further input capacitor for this variant", names)
    base = min(co._dist(ctx.static, it.ic, it.ic_pads, b, po) for b in it.larger)
    sweep = [(m, f, round(it.tol * f)) for m, f in labels()]
    ifp = ctx.static.footprints[it.ic]
    targets = D._pad_centres(ifp, it.ic_pads, ctx.pose(it.ic))
    cfp = ctx.static.footprints[it.small.row]
    return _move_to(
        ctx, kind, variant, co.RULE_ID, it.small.row, it.small.pads, targets, sweep, it.tol, cfp.ref,
        f"input capacitor {cfp.ref} of {it.entry} moved {nm_to_mm(it.tol):g} mm x factor beyond the nearest larger capacitor",
        True, base,
    )  # fmt: skip


# --------------------------------------------------------------------------- PWR-FB-NODE


def gen_fbnode_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    from copperlint.rules.builtin import pwr_fb_node as fn

    kind = "fbnode_far"
    names = [m for m, _ in labels()]
    limit = ctx.limits.mm(fn.RULE_ID, "max_spread_mm") or round(fn.PARAMS["max_spread_mm"].default * 1e6)  # type: ignore[operator]
    rctx = RuleContext(fn.RULE_ID, 1.0, {}, facts=ctx.facts, params={})
    regs = [
        r
        for r in sw.read_regulators(ctx.static, ctx.intent, rctx, fn.RULE_ID)
        if r.feedback_net is not None and not r.direct_sense and r.divider and r.feedback_pin is not None
    ]
    cands: list[tuple[str, int, int, int]] = []  # (entry, resistor row, ic row, ic pad)
    for r in regs:
        assert r.feedback_pin is not None and r.feedback_net is not None
        ic = ctx.static.footprints[r.ic]
        if not _quiet_ref(ctx, fn.RULE_ID, ic.ref, 0) or any(
            ctx.static.footprints[d].ref == ic.ref for d in r.divider
        ):
            continue
        for d in r.divider:
            if any(p.net == r.feedback_net and p.number for p in ctx.static.footprints[d].pads) and not bool(
                ctx.placement.locked[d]
            ):
                cands.append((r.id, d, r.feedback_pin.fp, r.feedback_pin.pad))
    if not cands:
        return skips(
            kind,
            variant,
            "no approved regulators entry with a feedback pin and a divider resistor on the feedback net (supply one with --intent-dir)",
            names,
        )
    chosen = pick(ctx, kind, sorted(cands), variant)
    if chosen is None:
        return skips(kind, variant, "no further candidate for this variant", names)
    eid, row, irow, ipad = chosen
    fp = ctx.static.footprints[row]
    pads = [
        i for i, p in enumerate(fp.pads) if p.net == ctx.static.footprints[irow].pads[ipad].net and p.number
    ]
    targets = D._pad_centres(ctx.static.footprints[irow], [ipad], ctx.pose(irow))
    sweep = [(m, f, round(limit * f)) for m, f in labels()]
    ic_ref = ctx.static.footprints[irow].ref
    return _move_to(
        ctx, kind, variant, fn.RULE_ID, row, pads, targets, sweep, limit, ic_ref,
        f"divider resistor {fp.ref} of {eid} moved from the feedback pin of {ic_ref}", False, 0,
    )  # fmt: skip


GENERATORS_PSU_NEXT: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "cin_far": gen_cin_far,
    "fbnode_far": gen_fbnode_far,
}

RULE_OF_KIND_PSU_NEXT: Final[Mapping[str, str]] = {
    "cin_far": "PWR-CIN-ORDER",
    "fbnode_far": "PWR-FB-NODE",
}
