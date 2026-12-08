"""ACCAP-POS: the AC-coupling capacitor of a serial pair sits next to one end of its line.

For each series capacitor on a fast differential pair (see ``_accap``) the rule measures the smallest
pad-centre distance from the capacitor to a pad of an active part (IC or connector) on either of its two
nets, and fires above ``max_dist_mm``. Transmitter-end and connector-end policies both put the capacitor
beside a part, so a capacitor in the middle of the line is what the check finds. Two more checks are off
until a limit turns them on, normally from an interface profile:

* ``value``: the capacitance is outside ``min_cap_nf`` .. ``max_cap_nf`` (PCIe Gen 3 and later 176-265 nF,
  Gen 1 and 2 75-200 nF);
* ``package``: the capacitor body is larger than ``max_package`` (TI: 0402 at most for PCIe).

The distance is exact under placement moves; the other checks do not depend on the placement.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _accap as ac
from copperlint.rules.builtin import _mixed_pairs as mp
from copperlint.rules.builtin._prox import as_map, fmt_mm, pad_centre
from copperlint.rules.builtin._soft_common import Pose, poses
from copperlint.rules.params import net_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "ACCAP-POS"
_KEYS: frozenset[KeyKind] = frozenset({"part", "net"})
_PKG_RANK: Final = {"chip_0201": 0, "chip_0402": 1, "chip_0603": 2, "chip_0805": 3, "chip_1206plus": 4}
_PKG_LIMIT: Final = {"0201": 0, "0402": 1, "0603": 2}

PARAMS: Mapping[str, Param] = {
    "max_dist_mm": Param(
        10.0,
        "mm",
        "(heuristic) PCIe guides place the capacitor near the transmit end (Altium, TI SNLA426) and give no "
        "number; the receiver or connector datasheet decides",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_cap_nf": Param(
        0.0,
        "nF",
        "off at 0; interface profiles set it: PCIe Gen 3 and later 176 nF, Gen 1 and 2 75 nF",
        minimum=0.0,
        keys=_KEYS,
        stricter="higher",
    ),
    "max_cap_nf": Param(
        0.0,
        "nF",
        "off at 0; interface profiles set it: PCIe Gen 3 and later 265 nF, Gen 1 and 2 200 nF",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_package": Param(
        "off",
        "text",
        "off by default; TI SNLA426 and SN75LVPE5412: 0402 maximum body size for PCIe AC capacitors",
        choices=("off", "0201", "0402", "0603"),
        keys=_KEYS,
    ),
}


def _terms(
    static: BoardStatic, links: Sequence[ac.Link], ctx: RuleContext
) -> tuple[list[mp.Term], list[tuple[ac.Leg, Limit, Limit, Limit, Limit]]]:
    fps = static.footprints
    terms: list[mp.Term] = []
    per_leg: list[tuple[ac.Leg, Limit, Limit, Limit, Limit]] = []
    for link in links:
        for leg in (*link.legs_p, *link.legs_n):
            keys: list[InstanceKey] = [part_key(fps[leg.cap]), net_key(leg.net)]
            dist = ctx.limit_for("max_dist_mm", PARAMS, keys)
            lo = ctx.limit_for("min_cap_nf", PARAMS, keys)
            hi = ctx.limit_for("max_cap_nf", PARAMS, keys)
            pkg = ctx.limit_for("max_package", PARAMS, keys)
            per_leg.append((leg, dist, lo, hi, pkg))
            if leg.ends:
                options = tuple(
                    (leg.cap, cp, er, ep) for cp in (leg.near_pad, leg.far_pad) for er, ep in leg.ends
                )
                terms.append(
                    mp.Term(
                        f"{fps[leg.cap].key}|{leg.net}",
                        options,
                        mm_to_nm(float(dist.value)),
                        dist,
                        "position",
                    )
                )
    return terms, per_leg


def _static_findings(
    static: BoardStatic,
    pose: Sequence[Pose],
    per_leg: Sequence[tuple[ac.Leg, Limit, Limit, Limit, Limit]],
    ctx: RuleContext,
) -> list[Violation]:
    fps = static.footprints
    out: list[Violation] = []
    for leg, _, lo, hi, pkg in per_leg:
        fp = fps[leg.cap]
        lo_nf, hi_nf = float(lo.value), float(hi.value)
        if (lo_nf > 0 or hi_nf > 0) and leg.value_pf is None:
            ctx.unknown(
                f"{RULE_ID}:value_unknown", f"{fp.ref}: capacitance not readable from the value", (fp.ref,)
            )
        elif leg.value_pf is not None and (
            (lo_nf > 0 and leg.value_pf < lo_nf * 1000) or (hi_nf > 0 and leg.value_pf > hi_nf * 1000)
        ):
            lim = lo_nf if (lo_nf > 0 and leg.value_pf < lo_nf * 1000) else hi_nf
            ref = lo if lim == lo_nf and lo_nf > 0 and leg.value_pf < lo_nf * 1000 else hi
            out.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    f"{fp.key}|{leg.net}|value",
                    leg.value_pf,
                    round(lim * 1000),
                    "none",
                    pad_centre(fp, leg.near_pad, pose[leg.cap]),
                    cost=1.0,
                    nets=(leg.net,),
                    extra={
                        "problem": "value",
                        "cap": fp.ref,
                        "value_nf": leg.value_pf / 1000,
                        "window": f"{lo_nf:g}-{hi_nf:g} nF",
                    },
                    limit_ref=ref,
                )
            )
        if str(pkg.value) != "off":
            if leg.package not in _PKG_RANK:
                ctx.unknown(f"{RULE_ID}:package_unknown", f"{fp.ref}: package class {leg.package}", (fp.ref,))
            elif _PKG_RANK[leg.package] > _PKG_LIMIT[str(pkg.value)]:
                out.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        f"{fp.key}|{leg.net}|package",
                        _PKG_RANK[leg.package],
                        _PKG_LIMIT[str(pkg.value)],
                        "none",
                        pad_centre(fp, leg.near_pad, pose[leg.cap]),
                        cost=1.0,
                        nets=(leg.net,),
                        extra={
                            "problem": "package",
                            "cap": fp.ref,
                            "package": leg.package,
                            "max": str(pkg.value),
                        },
                        limit_ref=pkg,
                    )
                )
    return out


def _links(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[ac.Link], RuleContext]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    return ac.find_links(static, intent, ctx), ctx


class AccapPos:
    id = RULE_ID
    holds_routing = False
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        links, rctx = _links(static, intent, ctx)
        if not links:
            ctx.not_applicable("no differential pair with a series capacitor on a fast net")
            return []
        terms, per_leg = _terms(static, links, rctx)
        pose = poses(placement)
        out: list[Violation] = []
        s = mp.make_state(static, placement, terms, ctx.weight)
        for term, d in zip(s.terms, s.dist, strict=True):
            cost = mp.cost_of(term, d)
            if cost <= 0.0:
                continue
            _, (ra, pa, rb, pb) = mp.distance(static, term, pose)
            a, b = static.footprints[ra], static.footprints[rb]
            net = term.key.split("|", 1)[1]
            out.append(
                Violation(
                    RULE_ID,
                    (a.key, b.key),
                    (a.ref, b.ref),
                    f"{term.key}|position",
                    d,
                    term.limit,
                    "mm",
                    pad_centre(a, pa, pose[ra]),
                    cost=cost,
                    nets=(net,),
                    pins=(f"{a.ref}.{a.pads[pa].number}", f"{b.ref}.{b.pads[pb].number}"),
                    extra={
                        "problem": "position",
                        "cap": a.ref,
                        "target": b.ref,
                        "target_pin": b.pads[pb].number,
                    },
                    limit_ref=term.limit_ref,
                    side="both" if pose[ra][3] != pose[rb][3] else ("bottom" if pose[ra][3] else "top"),
                )
            )
        out.extend(_static_findings(static, pose, per_leg, ctx))
        return out

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        links, _ = _links(static, intent, ctx)
        legs = sum(len(k.legs_p) + len(k.legs_n) for k in links)
        return legs, len({v.discriminator.rsplit("|", 1)[0] for v in violations})

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        links, rctx = _links(static, intent, ctx)
        terms, _ = _terms(static, links, rctx)
        return mp.make_state(static, placement, terms, ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, mp.PairState)
        return mp.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, mp.PairState)
        return mp.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        if e.get("problem") == "value":
            return (
                f"{e.get('cap')} is {e.get('value_nf'):g} nF; the window for this link is {e.get('window')}."
            )
        if e.get("problem") == "package":
            return f"{e.get('cap')} is a {e.get('package')} part; the largest allowed here is {e.get('max')}."
        return (
            f"AC-coupling capacitor {e.get('cap')} is {fmt_mm(v.measured)} mm from {e.get('target')} "
            f"(limit {fmt_mm(v.limit or 0)} mm): move it to the transmit end or the connector."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        if e.get("problem") == "position":
            return [
                FixAction(
                    "place_adjacent",
                    {
                        "ref": str(e.get("cap")),
                        "target_ref": str(e.get("target")),
                        "target_pin": str(e.get("target_pin")),
                    },
                )
            ]
        return []


REGISTRY.register(AccapPos())
