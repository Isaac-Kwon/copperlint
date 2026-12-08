# ruff: noqa: E501
"""Known-defect generators for the analog-supply placement rules (PSU-AN-LDO, PDN-CAPSET).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule
that must fire, and sweeps the magnitude against the rule's resolved limit (1.1x, 2x, 5x, plus a 0.9x control
that must stay quiet).

* ``ldo_cap_far``: the only input or output capacitor of an approved ``ldos`` entry is moved away from the
  regulator pin (PSU-AN-LDO ``in_far`` / ``out_far``); needs an entry (``--intent-dir``);
* ``capset_far``: a capacitor that a decoupling requirement counts is moved away from its IC. The board has
  no vendor table, so the requirement is built from the board itself: one rail of an IC with at least one
  fitted decoupling capacitor, ``min_count`` the number of capacitors of the most common value on that rail
  within the distance of the farthest of them, ``max_dist_mm`` that distance rounded up to 0.5 mm (at least
  1 mm). The board is then quiet by construction and the move must break the count (PDN-CAPSET). This
  tests the mechanism, not any vendor's numbers.

PSU-AN-ORDER is a netlist rule and has no generator (it needs a changed net); PSU-AN-LDO ``flow`` and the
other netlist checks are covered by metamorphic unit tests.

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any, Final

from copperlint.copper import PadRef
from copperlint.core.units import nm_to_mm
from copperlint.intent.facts import parse_capacitance
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _pose_terms as pt
from copperlint.rules.builtin import _psu as ps
from copperlint.rules.builtin import psu_an_ldo as ldo_rule
from copperlint.tools import defects as D
from copperlint.tools.defects_ms_next import _choose, _move_part, _skips, _sweep

Result = D.Result
CAPSET_ID: Final = "RECALL_CAPSET"


def gen_ldo_cap_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "ldo_cap_far"
    sweep = _sweep(ctx, "PSU-AN-LDO", "max_cap_dist_mm", 5.0)
    limit = ctx.limits.mm("PSU-AN-LDO", "max_cap_dist_mm") or round(5.0 * 1e6)
    rctx = RuleContext("PSU-AN-LDO", 1.0, {}, facts=ctx.facts, params={})
    quiet = ctx.base_refs("PSU-AN-LDO")
    cands: list[tuple[str, int, int, int, str]] = []
    for ldo in ldo_rule._read(ctx.static, ctx.intent, rctx):
        for side, pin, caps in (("input", ldo.in_pad, ldo.in_caps), ("output", ldo.out_pad, ldo.out_caps)):
            rows = [r for r, _ in caps if r != ldo.row]
            if len(rows) == 1 and ctx.static.footprints[rows[0]].ref not in quiet:
                cands.append((ldo.id, rows[0], ldo.row, pin.pad, side))
    if not cands:
        return _skips(
            kind,
            variant,
            "no approved ldos entry with a single input or output capacitor (supply one with --intent-dir)",
            sweep,
        )
    got = _choose(
        ctx,
        kind,
        variant,
        "PSU-AN-LDO",
        sorted(cands),
        lambda c: (ctx.intent, ctx.static.footprints[c[1]].ref),
    )
    if got is None:
        return _skips(kind, variant, "no regulator whose capacitor is quiet on the unmodified board", sweep)
    (eid, cap, lrow, lpad, side), _ = got
    pin_net = ctx.static.footprints[lrow].pads[lpad].net
    return _move_part(
        ctx, kind, variant, "PSU-AN-LDO", cap, lrow, lpad, sweep, limit, ctx.intent,
        f"{side} capacitor of {eid} moved from the regulator pin", hint_has="capacitor", ordered=False,
        pads=[i for i, p in enumerate(ctx.static.footprints[cap].pads) if p.net == pin_net],
    )  # fmt: skip


MAX_REACH_MM: Final = 10.0
"""Decoupling capacitors farther than this from the IC are not taken into the generated requirement."""


def _capset_candidates(ctx: D.BoardCtx) -> list[tuple[str, int, str, float, int, float, list[int]]]:
    """``(id, ic row, rail, value_f, count, max_dist_mm, cap rows)`` per IC rail: the capacitors of the most
    common value within ``MAX_REACH_MM`` of the IC's pads on the rail, and the distance of the farthest of
    them rounded up to 0.5 mm (at least 1 mm)."""
    roles = mx.roles_of(ctx.facts)
    kinds = {n["name"]: n["kind"] for n in ctx.facts.get("nets", ())}
    po = pt.PoseOf(tuple(ctx.pose(r) for r in range(len(ctx.static.footprints))))
    out: list[tuple[str, int, str, float, int, float, list[int]]] = []
    for row, fp in enumerate(ctx.static.footprints):
        if roles.get(fp.key) != "ic":
            continue
        for rail in sorted({p.net for p in fp.pads if p.net is not None and kinds.get(p.net) == "power"}):
            pads = [PadRef(row, i) for i, p in enumerate(fp.pads) if p.net == rail]
            by_value: dict[float, list[tuple[int, int]]] = {}
            for crow, cpad in ps.caps_to_ground(ctx.static, roles, kinds, rail):
                f = parse_capacitance(ctx.static.footprints[crow].field("Value"))
                same_side = po[crow][3] == po[row][3]  # the harness measures planar distance
                if crow != row and same_side and f is not None and 1e-9 <= f <= 1e-5:  # decoupling range only
                    d = min(ps.pad_dist(ctx.static, po, PadRef(crow, cpad), p) for p in pads)
                    if nm_to_mm(d) <= MAX_REACH_MM:
                        by_value.setdefault(float(f), []).append((crow, d))
            if not by_value:
                continue
            value, group = max(sorted(by_value.items()), key=lambda kv: len(kv[1]))
            reach = max(1.0, math.ceil(nm_to_mm(max(d for _, d in group)) * 2) / 2)
            out.append(
                (
                    f"{CAPSET_ID}_{fp.ref}_{rail}",
                    row,
                    rail,
                    value,
                    len(group),
                    reach,
                    sorted(c for c, _ in group),
                )
            )
    return out


def gen_capset_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "capset_far"
    default_sweep = _sweep(ctx, "PDN-CAPSET", "max_dist_mm", 3.0)
    if ctx.ruleset is None:
        return _skips(kind, variant, "no rule set to check the requirement against", default_sweep)
    quiet = ctx.base_refs("PDN-CAPSET")
    cands = [c for c in _capset_candidates(ctx) if ctx.static.footprints[c[1]].ref not in quiet]
    if not cands:
        return _skips(
            kind, variant, "no IC rail with a fitted decoupling capacitor near the IC", default_sweep
        )

    def make(c: Any) -> tuple[Mapping[str, Any], str]:
        eid, row, rail, value, count, reach, _members = c
        entry = {
            "id": eid,
            "ic": ctx.static.footprints[row].ref,
            "rail": rail,
            "items": [{"value_f": value, "min_count": count, "max_dist_mm": reach}],
            "provenance": {"by": "human"},
            "status": "approved",
        }
        intent: dict[str, Any] = {k: v for k, v in ctx.intent.items()}
        intent["decap_requirements"] = [*(ctx.intent.get("decap_requirements") or []), entry]
        return intent, ctx.static.footprints[row].ref

    got = _choose(ctx, kind, variant, "PDN-CAPSET", sorted(cands, key=lambda c: c[0]), make)
    if got is None:
        return _skips(kind, variant, "no requirement that is quiet on the unmodified board", default_sweep)
    (eid, irow, rail, _value, _count, reach, members), intent = got
    sweep = [(m, round(reach * 1e6 * f), f) for (m, _, f) in default_sweep if f is not None] or default_sweep
    po = pt.PoseOf(tuple(ctx.pose(r) for r in range(len(ctx.static.footprints))))
    fps = ctx.static.footprints
    pads = [PadRef(irow, i) for i, p in enumerate(fps[irow].pads) if p.net == rail]

    def nearest(r: int) -> int:
        cap_pads = [i for i, q in enumerate(fps[r].pads) if q.net == rail]
        return min(ps.pad_dist(ctx.static, po, PadRef(r, i), p) for i in cap_pads for p in pads)

    row = min(members, key=nearest)  # the member nearest the IC moves, so the shortfall is one capacitor
    return _move_part(
        ctx, kind, variant, "PDN-CAPSET", row, irow, [p.pad for p in pads], sweep, round(reach * 1e6), intent,
        f"a counted capacitor of {eid} moved from the IC", hint_has="required", ordered=False,
        pads=[i for i, q in enumerate(fps[row].pads) if q.net == rail],
    )  # fmt: skip


GENERATORS_PSU_ANALOG: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "ldo_cap_far": gen_ldo_cap_far,
    "capset_far": gen_capset_far,
}

RULE_OF_KIND_PSU_ANALOG: Final[Mapping[str, str]] = {
    "ldo_cap_far": "PSU-AN-LDO",
    "capset_far": "PDN-CAPSET",
}
