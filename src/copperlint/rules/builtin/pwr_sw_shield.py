# ruff: noqa: E501
"""PWR-SW-SHIELD: no sensitive copper sits directly over or under the switch node or the inductor.

Capacitive coupling to the switch node does not stop at the layer: a trace on the next layer, straight
under the switch-node copper or the coil, couples through the thin dielectric far more strongly than a
neighbour on the same layer. For every approved ``regulators`` entry the rule looks at each copper layer
with switch-node copper (pads, tracks, pours of ``switch_nets``) and at the inductor body on its mounting
layer, and reports sensitive copper on an adjacent layer whose outline lies within ``margin_mm`` of it in
plan view (overlap included). A ground plane or an empty area on the adjacent layer is the cure and is not
reported. Sensitive nets are the same as PWR-SW-CLEAR reads.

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
from copperlint.rules.params import group_key, net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PWR-SW-SHIELD"
_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})

PARAMS: Mapping[str, Param] = {
    "margin_mm": Param(
        0.2,
        "mm",
        "(heuristic) plan-view distance within which sensitive copper on an adjacent layer counts as under "
        "the switch node or the inductor (fringing allowance); vendor notes ask for a ground plane between "
        "the sense path and the switch node without a distance (TI LM5166 data sheet, section 10.1, item 8: "
        "route the sense path 'on the other side of a shielding layer')",
        minimum=0.001,
        keys=_KEYS,
        stricter="higher",
    ),
}


class PwrSwShield(sw.RoutedRule):
    id = RULE_ID
    params: Mapping[str, Param] = PARAMS
    not_applicable_reason = (
        "no approved regulators entry with a switch node and a sensitive net "
        "(analog nets, a sensitive net class, sensitive_nets or a feedback net)"
    )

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
                    for adj in model.adjacent_layers(layer):
                        for other in sens:
                            keys: list[InstanceKey] = [group_key(f"{sw.SECTION}/{reg.id}"), net_key(other)]
                            lim = ctx.limit_for("margin_mm", PARAMS, keys)
                            margin = mm_to_nm(float(lim.value))
                            near = sw.shapes_with_pads(model, other, adj, hz.grow(box, margin))
                            if not near:
                                continue
                            checked += 1
                            got = sw.tagged_gap(
                                [(None if f == reg.inductor else f, s) for f, s in src],
                                [(None, s) for _, s in near],
                                margin,
                            )
                            if got is None:
                                continue
                            found.append(
                                Violation(
                                    RULE_ID,
                                    (ic.key,),
                                    (ic.ref,),
                                    f"{reg.id}|{kind}|{other}|{lname}|{model.layers[adj]}",
                                    got[0],
                                    margin,
                                    "mm",
                                    got[1],
                                    cost=(margin - got[0]) / margin,
                                    nets=(*(reg.switch_nets if kind == "switch" else ()), other),
                                    extra={
                                        "entry": reg.id,
                                        "source": kind,
                                        "net": other,
                                        "layer": lname,
                                        "adjacent_layer": model.layers[adj],
                                    },
                                    limit_ref=lim,
                                )
                            )
        return found, checked, usable

    def hint(self, v: Violation) -> str:
        e = v.extra
        what = "the switch node" if e.get("source") == "switch" else "the inductor"
        return (
            f"{e.get('net')} on {e.get('adjacent_layer')} runs under {what} ({e.get('layer')}); "
            "move it off, or put a ground plane between."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": "layer"})]


REGISTRY.register(PwrSwShield())
