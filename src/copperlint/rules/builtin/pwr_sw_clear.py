# ruff: noqa: E501
"""PWR-SW-CLEAR: the switch node and the inductor keep their distance from sensitive nets.

The switch node swings from rail to rail in nanoseconds and the inductor's winding follows it, so copper
of an analog, feedback or reference net that runs beside either one picks up the edges through the stray
capacitance between them. For every approved ``regulators`` entry the rule measures, per copper layer, the
smallest edge-to-edge clearance from the switch-node copper (tracks, vias, pours, pads of the entry's
``switch_nets``) and from the inductor body to the copper of every sensitive net, and reports each
(switch node or inductor, sensitive net, layer) below the limit. Sensitive nets are the analog nets of the
mixed-signal sections, nets of a ``sensitive`` or ``analog`` net class, the entry's ``sensitive_nets`` and
its feedback net; the regulator's own power nets, ground and plane nets are not judged, and two pads of one
package are not compared (the package fixes that spacing).

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, InstanceKey, KeyKind, Param, RuleContext, Violation
from copperlint.rules.builtin import _hiz as hz
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.params import group_key, net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PWR-SW-CLEAR"
_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})

PARAMS: Mapping[str, Param] = {
    "min_clearance_mm": Param(
        1.0,
        "mm",
        "(heuristic) smallest clearance of switch-node copper and the inductor body to a sensitive net on the "
        "same layer; vendor layout notes say to keep sensitive traces away from the switch node and the coil "
        "without a distance (TI LM5166 data sheet, section 10.1.2: route the voltage sense trace 'keeping "
        "away from the SW node'; Analog Devices RAQ issue 164, the coil swings like the switch node, "
        "secondary). Set min_clearance_mm from the converter's edge rate and the victim's tolerance",
        minimum=0.001,
        keys=_KEYS,
        stricter="higher",
    ),
}


def _cost(measured: int, limit: int) -> float:
    return (limit - measured) / limit


class PwrSwClear(sw.RoutedRule):
    id = RULE_ID
    params: Mapping[str, Param] = PARAMS
    not_applicable_reason = "no approved regulators entry with a switch node and a sensitive net (analog nets, a sensitive net class, sensitive_nets or a feedback net)"

    def evaluate(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> tuple[list[Violation], int, int]:
        model = pp.copper_of(ctx, static, placement, routing)
        ctx = with_overrides(ctx, static, intent, PARAMS)
        regs = sw.read_regulators(static, intent, ctx, RULE_ID)
        found: list[Violation] = []
        checked = 0
        usable = 0
        for reg in regs:
            sens = sorted(sw.sensitive_nets(static, intent, ctx, reg))
            usable += bool(sens)
            ic = static.footprints[reg.ic]
            body = None
            body_layer = 0
            if reg.inductor is not None:
                body, side = sw.inductor_body(model, static, placement, reg.inductor)
                body_layer = sw.mount_layer(model, side)
            for layer, lname in enumerate(model.layers):
                sources: list[tuple[str, list[tuple[int | None, hz.Shape]]]] = []
                mine: list[tuple[int | None, hz.Shape]] = []
                for n in reg.switch_nets:
                    mine += sw.shapes_with_pads(model, n, layer)
                if mine:
                    sources.append(("switch", mine))
                if body is not None and layer == body_layer:
                    sources.append(("inductor", [(reg.inductor, body)]))
                for kind, src in sources:
                    box = hz.bbox_of([s for _, s in src])
                    assert box is not None
                    for other in sens:
                        keys: list[InstanceKey] = [group_key(f"{sw.SECTION}/{reg.id}"), net_key(other)]
                        lim = ctx.limit_for("min_clearance_mm", PARAMS, keys)
                        limit = mm_to_nm(float(lim.value))
                        near = sw.shapes_with_pads(model, other, layer, hz.grow(box, limit))
                        if not near:
                            continue
                        checked += 1
                        got = sw.tagged_gap(src, near, limit)
                        if got is None:
                            continue
                        found.append(
                            Violation(
                                RULE_ID,
                                (ic.key,),
                                (ic.ref,),
                                f"{reg.id}|{kind}|{other}|{lname}",
                                got[0],
                                limit,
                                "mm",
                                got[1],
                                cost=_cost(got[0], limit),
                                nets=(*(reg.switch_nets if kind == "switch" else ()), other),
                                extra={
                                    "entry": reg.id,
                                    "source": kind,
                                    "net": other,
                                    "layer": lname,
                                },
                                limit_ref=lim,
                            )
                        )
        return found, checked, usable

    def hint(self, v: Violation) -> str:
        e = v.extra
        what = "the switch node" if e.get("source") == "switch" else "the inductor"
        return (
            f"{e.get('net')} is {fmt_mm(v.measured)} mm from {what} on {e.get('layer')} "
            f"(limit {fmt_mm(v.limit or 0)} mm); reroute it away or shorten the switch-node copper."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": "clearance"})]


REGISTRY.register(PwrSwClear())
