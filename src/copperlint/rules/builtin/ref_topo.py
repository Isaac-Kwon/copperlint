"""REF-TOPO: the bypass capacitors of a voltage reference sit at its output pin and at the converter's
reference pin, with no via between the pin and the capacitor, and the reference net feeds only the declared
loads.

For each ``references`` entry:

* ``out_cap``: the nearest capacitor on the output net is within ``max_out_cap_mm`` of the output pin;
* ``load_cap``: for each load pin (converter REF pin), the nearest capacitor on its net is within
  ``max_load_cap_mm`` of the pin. Capacitors are the entry's ``caps``, else every capacitor with a pad on
  the net;
* ``via_between`` (routed): the copper path from that capacitor to the pin has at most ``max_vias_between``
  vias;
* ``foreign_load``: an active pad (facts role ``ic`` or ``connector``) of another part on the reference nets
  that the entry does not declare, a branch off the reference tree.

An entry with ``internal: true`` names a converter that makes its own reference. Its ``output_pin`` (REFOUT,
VREF, REFCAP) carries the bypass capacitor: that term uses ``max_internal_cap_mm`` instead of
``max_out_cap_mm``, and the capacitor on a separate load pin keeps the load-pin term, so the two stay apart.
A load pin that is the output pin is judged once (as the output). The converter's own pads on the net are
not foreign loads; the via check also covers the output pin.

Distances are pad-centre distances (through the board when the parts are on opposite sides). Whether digital
copper runs between the reference and the pin is MS-DIG-AWAY and AN-DIG-UNDER (the reference nets are
victims there), and the shared return is REF-KELVIN.

The distances are exact under placement moves (``delta_cost``); the via check holds routed copper at its
start value."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _mixed_pairs as mp
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._prox import as_map, fmt_mm, pad_centre
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.params import group_key, part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "REF-TOPO"
HOLDER_ROLES = frozenset({"ic", "connector"})

PARAMS: Mapping[str, Param] = {
    "max_out_cap_mm": Param(
        5.0,
        "mm",
        "(heuristic) reference output capacitor to output pin; the data sheet of the reference decides "
        "(TI REF34, REF70: output capacitor value and ESR stated, no distance)",
        minimum=0.0,
        keys=frozenset({"pin", "part", "group"}),
        stricter="lower",
    ),
    "max_internal_cap_mm": Param(
        2.54,
        "mm",
        "(heuristic) bypass capacitor of a converter's internal reference to its reference pin (REFOUT, "
        "VREF, REFCAP); the same hundred-mil practice as the load pin, no data sheet gives it for every "
        "part; the converter's data sheet decides",
        minimum=0.0,
        keys=frozenset({"pin", "part", "group"}),
        stricter="lower",
    ),
    "max_load_cap_mm": Param(
        2.54,
        "mm",
        "(heuristic) reference-pin capacitor to the converter pin; TI ADS8881 data sheet (SBAS547D) 13.1: "
        "'by placing the capacitor within 0.1-inches from the pin' (per-part example, 2 nH budget)",
        minimum=0.0,
        keys=frozenset({"pin", "part", "group"}),
        stricter="lower",
    ),
    "max_vias_between": Param(
        0,
        "count",
        "(heuristic) vias on the copper path from the capacitor to the pin; TI e2e 'SAR ADC PCB layout: the "
        "reference path' and ADS8661 / ADS8664 data sheets: no vias between the reference pins and "
        "the capacitors",
        minimum=0,
        keys=frozenset({"pin", "part", "group"}),
        stricter="lower",
    ),
    "exempt": Param(
        False,
        "none",
        "per-instance exemption: this part may load the reference net although the entry does not list it",
        keys=frozenset({"part", "group"}),
        board=False,
    ),
}


def _caps_on(
    static: BoardStatic, ref: mx.Reference, roles: Mapping[str, str], net: str
) -> list[tuple[int, int]]:
    """``(row, pad)`` of capacitor pads on ``net``."""
    out: list[tuple[int, int]] = []
    for row, fp in enumerate(static.footprints):
        if row == ref.row or (ref.caps and row not in ref.caps):
            continue
        if not ref.caps and not mx.is_capacitor(fp.ref, roles.get(fp.key)):
            continue
        out.extend((row, i) for i, p in enumerate(fp.pads) if p.net == net)
    return out


def _terms(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, refs: list[mx.Reference]
) -> list[mp.Term]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    roles = mx.roles_of(ctx.facts)
    terms: list[mp.Term] = []
    for r in refs:
        rfp = static.footprints[r.row]
        gk = group_key(f"references/{r.id}")
        if r.output is not None and (net := mx.net_of(static, r.output)) is not None:
            caps = _caps_on(static, r, roles, net)
            if caps:
                lim = ctx.limit_for(
                    "max_internal_cap_mm" if r.internal else "max_out_cap_mm",
                    PARAMS,
                    (pin_key(rfp, r.output.pad), part_key(rfp), gk),
                )
                opts = tuple((row, i, r.output.fp, r.output.pad) for row, i in caps)
                terms.append(
                    mp.Term(
                        f"{r.id}|{mx.pad_name(static, r.output)}",
                        opts,
                        mm_to_nm(float(lim.value)),
                        lim,
                        "out_cap",
                    )
                )
            else:
                ctx.unknown(f"{RULE_ID}:no_cap", f"{r.id}: no capacitor on the output net {net}", (rfp.ref,))
        for load in r.loads:
            if r.internal and load == r.output:
                continue  # judged as the output
            net = mx.net_of(static, load)
            if net is None:
                continue
            lfp = static.footprints[load.fp]
            caps = _caps_on(static, r, roles, net)
            if not caps:
                ctx.unknown(
                    f"{RULE_ID}:no_cap",
                    f"{r.id}: no capacitor on net {net} of {mx.pad_name(static, load)}",
                    (lfp.ref,),
                )
                continue
            lim = ctx.limit_for("max_load_cap_mm", PARAMS, (pin_key(lfp, load.pad), part_key(lfp), gk))
            opts = tuple((row, i, load.fp, load.pad) for row, i in caps)
            terms.append(
                mp.Term(
                    f"{r.id}|{mx.pad_name(static, load)}", opts, mm_to_nm(float(lim.value)), lim, "load_cap"
                )
            )
    return terms


def _evaluate_static(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    refs: list[mx.Reference],
) -> tuple[list[Violation], int]:
    """Findings that do not depend on part positions (foreign loads, vias between capacitor and pin) and the
    number of instances examined for them."""
    ctx = with_overrides(ctx, static, intent, PARAMS)
    roles = mx.roles_of(ctx.facts)
    model = pp.copper_of(ctx, static, placement, routing)
    pose = poses(placement)
    out: list[Violation] = []
    checked = 0
    for r in refs:
        rfp = static.footprints[r.row]
        gk = group_key(f"references/{r.id}")
        nets = sorted(
            {n for p in (r.output, *r.loads) if p is not None and (n := mx.net_of(static, p)) is not None}
        )
        allowed = {r.row} | {p.fp for p in r.loads}
        for net in nets:
            for pad in model.net_pads(net):
                fp = static.footprints[pad.fp]
                if pad.fp in allowed or roles.get(fp.key) not in HOLDER_ROLES:
                    continue
                checked += 1
                if ctx.limit_for("exempt", PARAMS, (part_key(fp), gk)).value:
                    continue
                out.append(
                    Violation(
                        RULE_ID,
                        (rfp.key, fp.key),
                        (rfp.ref, fp.ref),
                        f"{r.id}|{mx.pad_name(static, pad)}|foreign_load",
                        1,
                        0,
                        "count",
                        pad_centre(fp, pad.pad, pose[pad.fp]),
                        cost=1.0,
                        nets=(net,),
                        pins=(mx.pad_name(static, pad),),
                        extra={
                            "reference": rfp.ref,
                            "problem": "foreign_load",
                            "pin": mx.pad_name(static, pad),
                            "net": net,
                        },
                    )
                )
        if not (routing.tracks or routing.zones or routing.vias):
            continue
        checked_pins = list(r.loads)
        if r.internal and r.output is not None and r.output not in checked_pins:
            checked_pins.insert(0, r.output)
        for load in checked_pins:
            net = mx.net_of(static, load)
            if net is None or model.net(net).routing_state() == "unrouted":
                continue
            lfp = static.footprints[load.fp]
            caps = _caps_on(static, r, roles, net)
            best = None
            for row, i in caps:
                pa = PadRef(row, i)
                path = model.net(net).shortest_path(pa, load)
                if path is not None and (best is None or path.length < best[0]):
                    best = (path.length, path.via_count, pa)
            if best is None:
                continue
            checked += 1
            lim = ctx.limit_for("max_vias_between", PARAMS, (pin_key(lfp, load.pad), part_key(lfp), gk))
            if best[1] > int(lim.value):
                cfp = static.footprints[best[2].fp]
                out.append(
                    Violation(
                        RULE_ID,
                        (cfp.key, lfp.key),
                        (cfp.ref, lfp.ref),
                        f"{r.id}|{mx.pad_name(static, load)}|via_between",
                        best[1],
                        int(lim.value),
                        "count",
                        pad_centre(lfp, load.pad, pose[load.fp]),
                        cost=float(best[1] - int(lim.value)),
                        nets=(net,),
                        pins=(mx.pad_name(static, best[2]), mx.pad_name(static, load)),
                        extra={
                            "reference": static.footprints[r.row].ref,
                            "problem": "via_between",
                            "pin": mx.pad_name(static, load),
                            "net": net,
                        },
                        limit_ref=lim,
                    )
                )
    return out, checked


class RefTopo:
    id = RULE_ID
    holds_routing = True  # the via check holds routed copper at its start value
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P1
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
        refs = mx.read_references(static, intent, ctx, RULE_ID)
        if not refs:
            ctx.not_applicable("no approved references entry in the intent")
            return []
        pose = poses(placement)
        out: list[Violation] = []
        s = mp.make_state(static, placement, _terms(static, intent, ctx, refs), ctx.weight)
        for term, d in zip(s.terms, s.dist, strict=True):
            cost = mp.cost_of(term, d)
            if cost <= 0.0:
                continue
            _, (ra, pa, rb, pb) = mp.distance(static, term, pose)
            a, b = static.footprints[ra], static.footprints[rb]
            out.append(
                Violation(
                    RULE_ID,
                    (a.key, b.key),
                    (a.ref, b.ref),
                    f"{term.key}|{term.kind}",
                    d,
                    term.limit,
                    "mm",
                    pad_centre(a, pa, pose[ra]),
                    cost=cost,
                    pins=(f"{a.ref}.{a.pads[pa].number}", f"{b.ref}.{b.pads[pb].number}"),
                    extra={
                        "problem": term.kind,
                        "cap": a.ref,
                        "pin": f"{b.ref}.{b.pads[pb].number}",
                        "target": b.ref,
                        "target_pin": b.pads[pb].number,
                    },
                    limit_ref=term.limit_ref,
                    side="both" if pose[ra][3] != pose[rb][3] else ("bottom" if pose[ra][3] else "top"),
                )
            )
        found, _ = _evaluate_static(static, placement, routing, intent, ctx, refs)
        out.extend(found)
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
        """Instances are the distance terms (output cap and one per load pin), the foreign pads on the
        reference nets and the routed load pins whose via count was read."""
        refs = mx.read_references(static, intent, ctx, RULE_ID)
        _, statics = _evaluate_static(static, placement, routing, intent, ctx, refs)
        return len(_terms(static, intent, ctx, refs)) + statics, len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        refs = mx.read_references(static, intent, ctx, RULE_ID)
        return mp.make_state(static, placement, _terms(static, intent, ctx, refs), ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, mp.PairState)
        return mp.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, mp.PairState)
        return mp.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        p = e.get("problem")
        limit = fmt_mm(v.limit or 0)
        if p == "foreign_load":
            return (
                f"{e.get('pin')} also hangs on the reference net {e.get('net')} of {e.get('reference')}; "
                "the entry does not declare it as a load."
            )
        if p == "via_between":
            return (
                f"{v.measured} via(s) between the capacitor and {e.get('pin')} (limit {v.limit}): "
                "connect the capacitor pad straight to the pin."
            )
        return (
            f"{e.get('cap')} is {fmt_mm(v.measured)} mm from {e.get('pin')} (limit {limit} mm): "
            "move it to the pin."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        if e.get("problem") in ("out_cap", "load_cap"):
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


REGISTRY.register(RefTopo())
