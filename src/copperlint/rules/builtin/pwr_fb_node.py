# ruff: noqa: E501
"""PWR-FB-NODE: the high-impedance feedback node of a switching regulator stays tiny.

The node between the feedback pin and the divider resistors is the most noise-sensitive point of the
regulator. Its parts belong at the pin and it carries as little copper as possible. For every approved
``regulators`` entry with a divider (a fixed-output part has no such node and is left to PWR-FB-ROUTE) the
rule reports, by ``extra.kind``:

* ``spread``: the distance from the IC feedback pad to the farthest pad on the feedback net (the divider
  resistors and anything else on the node), pad centre to pad centre; needs no copper;
* ``copper``: the total track length on the feedback net, branches included (an arc counts as its chord);
* ``pour``: the largest filled zone piece on the feedback net, in mm2 (the node should not sit on a pour).

``spread`` reads the placement; ``copper`` and ``pour`` read routed copper that a placement move does not
move, so the placer holds the rule at its start value (``holds_routing``) and ``delta_cost`` is zero.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, KeyKind, Param, RuleContext, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PWR-FB-NODE"
_KEYS: frozenset[KeyKind] = frozenset({"group"})
MM2 = 1_000_000 * 1_000_000

PARAMS: Mapping[str, Param] = {
    "max_spread_mm": Param(
        6.0,
        "mm",
        "(heuristic) farthest pad on the feedback net from the IC feedback pad; vendor notes put the divider "
        "next to the feedback pin without a distance (TI LM70840-Q1 data sheet, section 8.4.1: divider near "
        "the FB pin 'reduces the FB trace length and related noise coupling')",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_node_copper_mm": Param(
        20.0,
        "mm",
        "(heuristic) total track length of the feedback net including branches; the node is high impedance, "
        "so every extra millimetre is antenna, no source gives a number",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_pour_mm2": Param(
        1.0,
        "mm2",
        "(heuristic) largest filled zone piece allowed on the feedback net; the node should carry no pour, "
        "the allowance only forgives a stray sliver",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


def _chord(a: tuple[int, int], b: tuple[int, int]) -> int:
    return math.isqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2)


class PwrFbNode(sw.RoutedRule):
    id = RULE_ID
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()
    not_applicable_reason = "no approved regulators entry with a feedback divider"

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
        regs = [
            r
            for r in sw.read_regulators(static, intent, ctx, RULE_ID)
            if r.feedback_net is not None and not r.direct_sense
        ]
        found: list[Violation] = []
        checked = 0
        has_copper = bool(routing.tracks or routing.arcs or routing.zones)
        for reg in regs:
            fb = reg.feedback_net
            assert fb is not None
            ic = static.footprints[reg.ic]
            keys = (group_key(f"{sw.SECTION}/{reg.id}"),)

            def emit(
                kind: str,
                measured: int,
                limit: int,
                unit: Any,
                at: tuple[int, int],
                lim: Any,
                extra: dict[str, Any],
                reg: sw.Regulator = reg,
                ic: Any = ic,
                fb: str = fb,
            ) -> None:
                found.append(
                    Violation(
                        RULE_ID,
                        (ic.key,),
                        (ic.ref,),
                        f"{reg.id}|{kind}",
                        measured,
                        limit,
                        unit,
                        at,
                        cost=(measured - limit) / limit,
                        nets=(fb,),
                        extra={"entry": reg.id, "kind": kind, "net": fb, **extra},
                        limit_ref=lim,
                    )
                )

            # ---- spread: the node's pads around the feedback pin
            src = reg.feedback_pin
            if src is None:
                mine = [PadRef(reg.ic, i) for i, p in enumerate(ic.pads) if p.net == fb and p.number]
                src = mine[0] if mine else None
            others = [p for p in model.net_pads(fb) if p.fp != reg.ic]
            if src is not None and others:
                lim_s = ctx.limit_for("max_spread_mm", PARAMS, keys)
                max_s = mm_to_nm(float(lim_s.value))
                c0 = model.pad(src).center
                far = max(others, key=lambda p: (_chord(c0, model.pad(p).center), p))
                checked += 1
                d = _chord(c0, model.pad(far).center)
                if d > max_s:
                    emit(
                        "spread",
                        d,
                        max_s,
                        "mm",
                        model.pad(far).center,
                        lim_s,
                        {"far_ref": static.footprints[far.fp].ref, "pin": ic.pads[src.pad].number},
                    )
            if not has_copper:
                continue

            # ---- copper: all track length on the node
            lim_c = ctx.limit_for("max_node_copper_mm", PARAMS, keys)
            max_c = mm_to_nm(float(lim_c.value))
            tracks = [routing.tracks[i] for i in model.net_tracks(fb)]
            arcs = [routing.arcs[i] for i in model.net_arcs(fb)]
            if tracks or arcs:
                total = sum(_chord(t.start, t.end) for t in tracks) + sum(
                    _chord(a.start, a.end) for a in arcs
                )
                checked += 1
                if total > max_c:
                    at = tracks[0].start if tracks else arcs[0].start
                    emit("copper", total, max_c, "mm", at, lim_c, {})

            # ---- pour: filled copper on the node
            lim_p = ctx.limit_for("max_pour_mm2", PARAMS, keys)
            max_p = round(float(lim_p.value) * MM2)
            islands = model.net_islands(fb)
            if islands:
                checked += 1
                big = max(islands, key=lambda i: (i.area2, i.id))
                area = big.area2 // 2
                if area > max_p:
                    bx = big.ring.bbox
                    emit(
                        "pour",
                        area,
                        max_p,
                        "mm2",
                        ((bx[0] + bx[2]) // 2, (bx[1] + bx[3]) // 2),
                        lim_p,
                        {"layer": model.layers[big.layer]},
                    )
        return found, checked, len(regs)

    def hint(self, v: Violation) -> str:
        e = v.extra
        kind = e.get("kind")
        if kind == "spread":
            return f"feedback node {e.get('net')} reaches {e.get('far_ref')}, {fmt_mm(v.measured)} mm from the feedback pin (limit {fmt_mm(v.limit or 0)} mm); put the divider at the pin."
        if kind == "copper":
            return f"feedback node {e.get('net')} carries {fmt_mm(v.measured)} mm of track (limit {fmt_mm(v.limit or 0)} mm); shorten and remove branches."
        return f"feedback node {e.get('net')} sits on a {v.measured / MM2:.2f} mm2 pour on {e.get('layer')} (limit {(v.limit or 0) / MM2:.2f} mm2); keep it off the pour."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if v.extra.get("kind") == "spread" and v.extra.get("far_ref"):
            return [
                FixAction(
                    "place_adjacent",
                    {
                        "ref": str(v.extra["far_ref"]),
                        "target_ref": v.refs[0],
                        "target_pin": str(v.extra.get("pin", "")),
                    },
                )
            ]
        return [
            FixAction(
                "reroute_hint", {"net": str(v.extra.get("net", "")), "change": str(v.extra.get("kind", ""))}
            )
        ]


REGISTRY.register(PwrFbNode())
