# ruff: noqa: E501
"""PROX-DECAP-HOME: a decoupling capacitor sits within reach of the IC it was fitted for.

PROX-DECAP assigns the capacitors of a rail to the supply pins within reach and does not judge a
capacitor that has none: a capacitor left far from its IC is silent there. This rule names the IC a
capacitor belongs to and reports the capacitor when its nearest supply pin of that IC is beyond
``max_distance_mm`` (pad-centre distance, through the board for parts on opposite sides). Distances up to
that reach are PROX-DECAP's business, so the two rules never report the same stretch.

Where the IC comes from is the ``homes`` parameter. ``declared`` (default) uses only the capacitors an
approved ``proximity_rules`` entry of PROX-DECAP ties to a target part (or pin): nothing is inferred.
``netlist`` adds every decoupling capacitor whose rail feeds exactly one IC, or whose sheet holds exactly
one of several ICs of the rail. A rail with several ICs the sheet does not separate is left ambiguous
(listed as unknown, no finding). A netlist-derived capacitor that sits beside another IC of its rail
(or a connector, or the series resistor, ferrite or inductor of a rail filter) within reach is not reported:
it plausibly serves that part (a regulator output capacitor, a connector bypass or a filter capacitor is the
usual case); every IC with a pad on the rail counts as a candidate
home, so an unlabelled supply pin makes a rail ambiguous instead of being skipped. The netlist mode is
off until the board, the ruleset or the command line turns it on.

Corpus note: on human boards many caps beyond 6 mm are accepted placements (rail filters, input and bulk
capacitors, regulator outputs), so a finding is a question to the designer, not a defect by itself.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _decap_home as dh
from copperlint.rules.builtin import _pose_terms as pt
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.params import net_key, pair_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PROX-DECAP-HOME"
_KEYS: frozenset[KeyKind] = frozenset({"pair", "part", "net"})
PARAMS: Mapping[str, Param] = {
    "max_distance_mm": Param(
        px.DECAP_REACH_MM,
        "mm",
        "(heuristic) farthest a decoupling capacitor may sit from its IC's nearest supply pin: the 6 mm "
        "ceiling cited for other-layer and far capacitors (Microchip PIC16(L)F18425/45 data sheet, section "
        "2.2.1) and the reach beyond which PROX-DECAP stops judging a capacitor",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "homes": Param(
        "declared",
        "text",
        "which capacitors have a known IC: `declared` = those an approved PROX-DECAP entry ties to a target; "
        "`netlist` also derives it from the rail (sole IC) or the schematic sheet; the netlist mode is off "
        "until turned on (heuristic: rail membership says which IC a capacitor serves only on a rail with "
        "one IC)",
        choices=("declared", "netlist"),
    ),
}


def _measure(static: BoardStatic, home: dh.Home, limit: int, at: pt.PoseOf) -> tuple[int, float]:
    fps = static.footprints
    t = static.stackup.board_thickness
    cap_fp, ic_fp = fps[home.cap], fps[home.ic]
    qc = at[home.cap]
    pc = px.pad_centre(cap_fp, px.pads_on_net(cap_fp, home.net)[0], qc)
    qi = at[home.ic]
    d = min(px.pad_distance(pc, qc[3], px.pad_centre(ic_fp, p, qi), qi[3], t) for p in home.pads)
    if d <= limit:
        return d, 0.0
    for row in home.others:
        qo = at[row]
        o_fp = fps[row]
        for p in px.pads_on_net(o_fp, home.net):
            if px.pad_distance(pc, qc[3], px.pad_centre(o_fp, p, qo), qo[3], t) <= limit:
                return d, 0.0
    return d, px.excess_cost(d, limit)


def _homes(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[dh.Home], list[dh.Ambiguous], list[str], RuleContext]:
    rctx = with_overrides(ctx, static, intent, PARAMS)
    netlist = str(rctx.param("homes", PARAMS)) == "netlist"
    homes, ambiguous, notes = dh.derive_homes(static, intent, ctx.facts, netlist=netlist)
    return homes, ambiguous, notes, rctx


def _limit(static: BoardStatic, home: dh.Home, ctx: RuleContext):  # noqa: ANN202
    cap_fp, ic_fp = static.footprints[home.cap], static.footprints[home.ic]
    keys: tuple[InstanceKey, ...] = (
        pair_key(part_key(cap_fp), part_key(ic_fp)),
        part_key(cap_fp),
        part_key(ic_fp),
        net_key(home.net),
    )
    lim = ctx.limit_for("max_distance_mm", PARAMS, keys)
    return lim, mm_to_nm(float(lim.value))


def _terms(
    static: BoardStatic, homes: Sequence[dh.Home], ctx: RuleContext
) -> list[tuple[pt.GTerm, dh.Home, int, Any]]:
    out: list[tuple[pt.GTerm, dh.Home, int, Any]] = []
    for home in homes:
        lim, nm = _limit(static, home, ctx)
        key = f"{static.footprints[home.cap].key}|{home.net}"

        def measure(at: pt.PoseOf, home: dh.Home = home, nm: int = nm) -> tuple[int, float]:
            return _measure(static, home, nm, at)

        term = pt.GTerm(key, (home.cap, home.ic, *home.others), measure)
        out.append((term, home, nm, lim))
    return out


class ProxDecapHome:
    id = RULE_ID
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
        homes, ambiguous, notes, rctx = _homes(static, intent, ctx)
        for note in notes:
            ctx.unknown("other", note)
        fps = static.footprints
        for amb in ambiguous:
            ctx.unknown(
                "decap_home_ambiguous",
                f"{RULE_ID}: {fps[amb.cap].ref} on {amb.net} could serve any of "
                f"{', '.join(fps[r].ref for r in amb.ics)}; no IC is chosen",
                refs=(fps[amb.cap].ref,),
                ids=(fps[amb.cap].key,),
            )
        if not homes:
            ctx.not_applicable(
                "no decoupling capacitor with a known IC: declare PROX-DECAP targets in the intent "
                "or set the homes parameter to netlist"
            )
            return []
        pose = pt.PoseOf(poses(placement))
        found: list[Violation] = []
        for term, home, nm, lim in _terms(static, homes, rctx):
            d, cost = term.measure(pose)
            if cost <= 0.0:
                continue
            cap_fp, ic_fp = fps[home.cap], fps[home.ic]
            t = static.stackup.board_thickness
            qc, qi = pose[home.cap], pose[home.ic]
            pc = px.pad_centre(cap_fp, px.pads_on_net(cap_fp, home.net)[0], qc)
            best = min(
                home.pads,
                key=lambda p: (px.pad_distance(pc, qc[3], px.pad_centre(ic_fp, p, qi), qi[3], t), p),
            )
            pin = px.pin_token(ic_fp, best)
            found.append(
                Violation(
                    RULE_ID,
                    (cap_fp.key, ic_fp.key),
                    (cap_fp.ref, ic_fp.ref),
                    term.key,
                    d,
                    nm,
                    "mm",
                    pc,
                    cost=cost,
                    side=px.pair_side(qc[3], qi[3]),
                    nets=(home.net,),
                    pins=(px.pin_token(cap_fp, px.pads_on_net(cap_fp, home.net)[0]), pin),
                    extra={"cap": cap_fp.ref, "ic": ic_fp.ref, "pin": pin, "source": home.source},
                    limit_ref=lim,
                )
            )
        return found

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        homes, _, _, _ = _homes(static, intent, ctx)
        return len(homes), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        homes, _, _, rctx = _homes(static, intent, ctx)
        return pt.make_state(static, placement, [t for t, *_ in _terms(static, homes, rctx)], ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, pt.GState)
        return pt.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, pt.GState)
        return pt.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = px.as_map(v.extra)
        how = {
            dh.DECLARED: "named in the intent",
            dh.SOLE_IC: "the only IC on its rail",
            dh.SHEET: "the only IC of its rail on the capacitor's sheet",
        }.get(str(e.get("source")), "")
        limit = px.fmt_mm(v.limit or 0)
        return (
            f"Decoupling capacitor {e.get('cap')} is {px.fmt_mm(v.measured)} mm from {e.get('ic')} pin "
            f"{px.split_pin(str(e.get('pin')))[1]} ({how}); limit {limit} mm: move it next to the IC."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = px.as_map(v.extra)
        ref, pin = px.split_pin(str(e.get("pin", "")))
        actions = [px.place_adjacent(str(e.get("cap")), ref, pin)]
        if v.side == "both":
            actions.append(FixAction("flip", {"ref": str(e.get("cap"))}))
        return actions


REGISTRY.register(ProxDecapHome())
