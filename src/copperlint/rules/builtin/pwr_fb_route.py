# ruff: noqa: E501
"""PWR-FB-ROUTE: the feedback path of a switching regulator is short, quiet and taken at the output.

The feedback pin is a high-impedance input to the error amplifier, so noise that couples onto its trace
becomes jitter and ripple on the output. For every approved ``regulators`` entry that names a feedback net
(or a feedback pin) the rule measures, on the routed copper:

* ``length``: the longest copper path of the feedback net from the IC pin to a divider pad (the divider
  belongs next to the pin; the sense trace to the output may be longer, it is the other net);
* ``switch_node``: the smallest clearance of the feedback copper to the switch-node copper, per layer;
* ``inductor``: the smallest clearance of the feedback copper to the inductor body on any layer (0 means
  the trace runs under the coil);
* ``tap``: the copper path along the output net from the divider's output-side pad to the nearest output
  capacitor pad (the divider senses the output where the capacitors are, not near the inductor).

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, KeyKind, Param, RuleContext, Violation
from copperlint.rules.builtin import _hiz as hz
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PWR-FB-ROUTE"
_KEYS: frozenset[KeyKind] = frozenset({"group"})

PARAMS: Mapping[str, Param] = {
    "max_length_mm": Param(
        15.0,
        "mm",
        "(heuristic) longest copper path of the feedback node from the IC pin to the divider; vendor notes "
        "ask for a short feedback trace with the divider next to the pin without a number (TI LM70840-Q1 "
        "data sheet, section 8.4.1: placing the divider near the FB pin 'reduces the FB trace length and "
        "related noise coupling')",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_clearance_mm": Param(
        1.0,
        "mm",
        "(heuristic) smallest clearance of feedback copper to the switch-node copper and the inductor body; "
        "vendor notes say 'away from' without a distance (TI LM5166 data sheet, section 10.1.2: keep the "
        "voltage sense trace away from the SW node; Analog Devices AN-1119: feedback paths away from "
        "switch nodes, secondary)",
        minimum=0.001,
        keys=_KEYS,
        stricter="higher",
    ),
    "max_tap_distance_mm": Param(
        20.0,
        "mm",
        "(heuristic) longest copper path along the output net from the divider's output-side pad to the "
        "nearest output capacitor pad; the sense point belongs at the output capacitors (TI LM70840-Q1 "
        "data sheet, section 8.4.1: the VOUT connection may be longer but must not run near the switch "
        "node), no number is given",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
}


def _pads_on(static: BoardStatic, rows: tuple[int, ...] | list[int], net: str) -> list[PadRef]:
    return [
        PadRef(r, i)
        for r in rows
        for i, p in enumerate(static.footprints[r].pads)
        if p.net == net and p.number
    ]


class PwrFbRoute(sw.RoutedRule):
    id = RULE_ID
    params: Mapping[str, Param] = PARAMS
    not_applicable_reason = "no approved regulators entry names a feedback net or feedback pin"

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
        regs = [r for r in sw.read_regulators(static, intent, ctx, RULE_ID) if r.feedback_net is not None]
        found: list[Violation] = []
        checked = 0
        has_copper = bool(routing.tracks or routing.arcs or routing.zones)
        for reg in regs:
            fb = reg.feedback_net
            assert fb is not None
            ic = static.footprints[reg.ic]
            keys = [group_key(f"{sw.SECTION}/{reg.id}")]

            def emit(
                kind: str,
                measured: int,
                limit: int,
                at: tuple[int, int],
                lim: Any,
                extra: dict[str, Any],
                nets: tuple[str, ...],
                disc: str,
                reg: sw.Regulator = reg,
                ic: Any = ic,
            ) -> None:
                found.append(
                    Violation(
                        RULE_ID,
                        (ic.key,),
                        (ic.ref,),
                        f"{reg.id}|{kind}|{disc}",
                        measured,
                        limit,
                        "mm",
                        at,
                        cost=(measured - limit) / limit
                        if kind in ("length", "tap")
                        else (limit - measured) / limit,
                        nets=nets,
                        extra={"entry": reg.id, "kind": kind, **extra},
                        limit_ref=lim,
                    )
                )

            sense_path = None
            if reg.direct_sense:
                # fixed output: the feedback pin is tied to the output net, there is no divider. The pin's
                # trace is a sense line to the output capacitors: judged by its own length (the tap limit)
                # and by clearance along that trace only (the rest of the output net is the power path).
                src = reg.feedback_pin
                if src is None:
                    mine = _pads_on(static, [reg.ic], fb)
                    src = mine[0] if mine else None
                c_pads = _pads_on(static, list(reg.output_caps), fb)
                if not c_pads:
                    ctx.unknown(
                        f"{RULE_ID}:no_output_caps",
                        f"regulators/{reg.id}: fixed-output feedback needs output_caps to judge the sense trace",
                    )
                elif src is not None and has_copper:
                    sense_path = model.net(fb).shortest_path(src, c_pads)
                    if sense_path is None:
                        ctx.unknown(
                            f"{RULE_ID}:unrouted",
                            f"regulators/{reg.id}: feedback pad has no copper path to the output capacitors",
                        )
                    else:
                        lim_t = ctx.limit_for("max_tap_distance_mm", PARAMS, keys)
                        max_tap = mm_to_nm(float(lim_t.value))
                        checked += 1
                        if sense_path.length > max_tap:
                            emit(
                                "tap",
                                sense_path.length,
                                max_tap,
                                model.pad(sense_path.dst).center,
                                lim_t,
                                {"net": fb, "direct": True},
                                (fb,),
                                fb,
                            )
            else:
                lim_len = ctx.limit_for("max_length_mm", PARAMS, keys)
                max_len = mm_to_nm(float(lim_len.value))
                src = reg.feedback_pin
                if src is None:
                    mine = _pads_on(static, [reg.ic], fb)
                    src = mine[0] if mine else None
                targets = _pads_on(static, list(reg.divider), fb) or [
                    p for p in model.net_pads(fb) if p.fp != reg.ic and p != src
                ]
                if src is not None and targets and has_copper:
                    lengths: list[tuple[int, PadRef]] = []
                    for t in targets:
                        path = model.net(fb).shortest_path(src, t)
                        if path is None:
                            ctx.unknown(
                                f"{RULE_ID}:unrouted", f"regulators/{reg.id}: feedback pad has no copper path"
                            )
                            continue
                        lengths.append((path.length, t))
                    if lengths:
                        checked += 1
                        worst, tpad = max(lengths, key=lambda x: (x[0], x[1]))
                        if worst > max_len:
                            emit(
                                "length",
                                worst,
                                max_len,
                                model.pad(tpad).center,
                                lim_len,
                                {"net": fb},
                                (fb,),
                                fb,
                            )

            # ---- clearance to the switch node and the inductor body
            lim_c = ctx.limit_for("min_clearance_mm", PARAMS, keys)
            clear = mm_to_nm(float(lim_c.value))
            body = None
            if reg.inductor is not None:
                body, _side = sw.inductor_body(model, static, placement, reg.inductor)
            sense_caps = sw.path_capsules(sense_path) if sense_path is not None else {}
            ind_pads = (
                [
                    model.pad(PadRef(reg.inductor, i)).ring
                    for i in range(len(static.footprints[reg.inductor].pads))
                ]
                if reg.inductor is not None and reg.direct_sense
                else []
            )
            for layer, lname in enumerate(model.layers):
                mine_fb: list[tuple[int | None, hz.Shape]]
                if reg.direct_sense:
                    # only the sense trace itself; a piece that starts at an inductor pad is the power path
                    mine_fb = [
                        (None, c)
                        for c in sense_caps.get(layer, [])
                        if not (ind_pads and hz.min_gap([c], ind_pads, 1) is not None)
                    ]
                else:
                    mine_fb = sw.shapes_with_pads(model, fb, layer)
                if not mine_fb:
                    continue
                box = hz.grow(hz.bbox_of([s for _, s in mine_fb]) or (0, 0, 0, 0), clear)
                swc: list[tuple[int | None, hz.Shape]] = []
                for n in reg.switch_nets:
                    swc += sw.shapes_with_pads(model, n, layer, box)
                if swc:
                    checked += 1
                    got = sw.tagged_gap(mine_fb, swc, clear)
                    if got is not None:
                        emit(
                            "switch_node",
                            got[0],
                            clear,
                            got[1],
                            lim_c,
                            {"net": fb, "layer": lname},
                            (fb, *reg.switch_nets),
                            lname,
                        )
                if body is not None:
                    checked += 1
                    got = hz.min_gap([s for _, s in mine_fb], [body], clear)
                    if got is not None:
                        emit(
                            "inductor",
                            got[0],
                            clear,
                            got[1],
                            lim_c,
                            {"net": fb, "layer": lname, "under": got[0] == 0},
                            (fb,),
                            lname,
                        )

            # ---- tap: divider to the output capacitors along the output net
            out = reg.output_net
            if out is not None and reg.divider and reg.output_caps and has_copper:
                lim_t = ctx.limit_for("max_tap_distance_mm", PARAMS, keys)
                max_tap = mm_to_nm(float(lim_t.value))
                d_pads = _pads_on(static, list(reg.divider), out)
                c_pads = _pads_on(static, list(reg.output_caps), out)
                if d_pads and c_pads:
                    best: tuple[int, PadRef] | None = None
                    for d in d_pads:
                        path = model.net(out).shortest_path(d, c_pads)
                        if path is not None and (best is None or path.length < best[0]):
                            best = (path.length, d)
                    if best is None:
                        ctx.unknown(
                            f"{RULE_ID}:unrouted",
                            f"regulators/{reg.id}: divider has no copper path to the output capacitors",
                        )
                    else:
                        checked += 1
                        if best[0] > max_tap:
                            emit(
                                "tap",
                                best[0],
                                max_tap,
                                model.pad(best[1]).center,
                                lim_t,
                                {"net": out},
                                (out,),
                                out,
                            )
        return found, checked, len(regs)

    def hint(self, v: Violation) -> str:
        e = v.extra
        kind = e.get("kind")
        lim = fmt_mm(v.limit or 0)
        if kind == "length":
            return f"feedback net {e.get('net')} is {fmt_mm(v.measured)} mm long (limit {lim} mm); put the divider at the pin."
        if kind == "tap":
            who = "the feedback pin senses" if e.get("direct") else "the divider senses"
            return f"{who} {e.get('net')} {fmt_mm(v.measured)} mm from the output capacitors (limit {lim} mm); take the sense point at the capacitors."
        if kind == "inductor":
            where = "under" if e.get("under") else f"{fmt_mm(v.measured)} mm from"
            return f"feedback {e.get('net')} runs {where} the inductor on {e.get('layer')} (limit {lim} mm); route it away."
        return f"feedback {e.get('net')} is {fmt_mm(v.measured)} mm from the switch node on {e.get('layer')} (limit {lim} mm); route it away."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [
            FixAction(
                "reroute_hint", {"net": str(v.extra.get("net", "")), "change": str(v.extra.get("kind", ""))}
            )
        ]


REGISTRY.register(PwrFbRoute())
