# ruff: noqa: E501
"""PWR-GATE-ROUTE: the gate drive of a discrete power stage is short, via-free and wide enough.

The gate loop of a switching FET carries the gate charge in nanoseconds: every extra millimetre of trace and
every via adds inductance that rings the gate and slows the switching. For every approved ``power_stages``
entry and every gate in it (driver pin, optional series gate resistor, FET gate pad) the rule follows the
shortest copper path from the driver pin to the gate pad, through the resistor when one is named (one path on
the driver net, one on the gate net), and reports by ``extra.kind``:

* ``length``: the summed path length above ``max_length_mm``;
* ``vias``: the layer changes on the path above ``max_vias``;
* ``width``: the narrowest track on the path below ``min_width_mm``.

A gate whose path has no copper (unrouted, or a pad not on the net) is listed as an unknown, never a
finding. Routed-only: placement moves do not move copper, so ``delta_cost`` is zero. Not built: the Kelvin
source return and the gate-versus-switch-node coupling (they need the FET's source pad roles and the
driver's return pin, which the entry does not carry).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.copper import PadRef
from copperlint.copper.values import CopperPath
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, KeyKind, Param, RuleContext, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, fmt_mm
from copperlint.rules.builtin._routed import pad_ref_of_pin
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "PWR-GATE-ROUTE"
SECTION = "power_stages"
_KEYS: frozenset[KeyKind] = frozenset({"group"})

PARAMS: Mapping[str, Param] = {
    "max_length_mm": Param(
        15.0,
        "mm",
        "(heuristic) longest copper path from the gate driver pin to the FET gate pad; vendor notes ask for "
        "the shortest possible gate trace without a number",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_vias": Param(
        0,
        "count",
        "(heuristic) layer changes allowed on the gate path; the catalog wording is 'ideally none'",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_width_mm": Param(
        0.2,
        "mm",
        "(heuristic) narrowest track on the gate path; a gate trace is a low-current path but a thin neck adds "
        "inductance and resistance to the drive, no source gives a number",
        minimum=0.001,
        keys=_KEYS,
        stricter="higher",
    ),
}


class PwrGateRoute(sw.RoutedRule):
    id = RULE_ID
    params: Mapping[str, Param] = PARAMS
    not_applicable_reason = "no approved power_stages entry"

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
        found: list[Violation] = []
        checked = 0
        entries = 0
        has_copper = bool(routing.tracks or routing.arcs or routing.zones)
        for n, e in enumerate(approved(intent, SECTION)):
            eid = str(e.get("id", f"stage{n}"))
            driver = resolve_token(static, intent, str(e.get("driver", "")))
            if driver is None:
                ctx.unknown(
                    f"{RULE_ID}:token", f"{SECTION}/{eid}: driver {e.get('driver')!r} names no single part"
                )
                continue
            entries += 1
            keys = (group_key(f"{SECTION}/{eid}"),)
            lim_len = ctx.limit_for("max_length_mm", PARAMS, keys)
            lim_via = ctx.limit_for("max_vias", PARAMS, keys)
            lim_w = ctx.limit_for("min_width_mm", PARAMS, keys)
            max_len, max_vias, min_w = (
                mm_to_nm(float(lim_len.value)),
                int(lim_via.value),
                mm_to_nm(float(lim_w.value)),
            )
            ic = static.footprints[driver]
            for g, raw in enumerate(as_list(e.get("gates"))):
                if not isinstance(raw, Mapping):
                    continue
                gate: Mapping[str, Any] = raw  # pyright: ignore[reportUnknownVariableType]
                src, why1 = pad_ref_of_pin(static, intent, str(gate.get("driver_pin", "")))
                dst, why2 = pad_ref_of_pin(static, intent, str(gate.get("gate_pin", "")))
                if src is None or dst is None:
                    ctx.unknown(f"{RULE_ID}:token", f"{SECTION}/{eid}: gate {g}: {why1 or why2}")
                    continue
                label = (
                    f"{eid}|{static.footprints[src.fp].ref}.{static.footprints[src.fp].pads[src.pad].number}"
                )
                hops = _hops(static, intent, gate, src, dst, ctx, eid, g)
                if hops is None or not has_copper:
                    continue
                paths: list[CopperPath] = []
                ok = True
                for net, a, b in hops:
                    path = model.net(net).shortest_path(a, b)
                    if path is None:
                        ctx.unknown(
                            f"{RULE_ID}:unrouted", f"{SECTION}/{eid}: gate {g} has no copper path on {net}"
                        )
                        ok = False
                        break
                    paths.append(path)
                if not ok:
                    continue
                checked += 1
                length = sum(p.length for p in paths)
                vias = sum(p.via_count for p in paths)
                widths = [p.min_width for p in paths if p.min_width is not None]
                nets = tuple(p.net for p in paths)
                at = model.pad(dst).center

                def emit(
                    kind: str,
                    measured: int,
                    limit: int,
                    lim: Any,
                    unit: Any,
                    cost: float,
                    label: str = label,
                    at: tuple[int, int] = at,
                    nets: tuple[str, ...] = nets,
                    eid: str = eid,
                    ic: Any = ic,
                ) -> None:
                    found.append(
                        Violation(
                            RULE_ID, (ic.key,), (ic.ref,), f"{label}|{kind}", measured, limit, unit, at,
                            cost=cost, nets=nets, extra={"entry": eid, "kind": kind, "net": nets[-1]}, limit_ref=lim,
                        )
                    )  # fmt: skip

                if length > max_len:
                    emit("length", length, max_len, lim_len, "mm", (length - max_len) / max_len)
                if vias > max_vias:
                    emit("vias", vias, max_vias, lim_via, "count", float(vias - max_vias) / max(max_vias, 1))
                if widths and min(widths) < min_w:
                    emit("width", min(widths), min_w, lim_w, "mm", (min_w - min(widths)) / min_w)
        return found, checked, entries

    def hint(self, v: Violation) -> str:
        e = v.extra
        kind = e.get("kind")
        if kind == "length":
            return f"gate path of {e.get('entry')} is {fmt_mm(v.measured)} mm long (limit {fmt_mm(v.limit or 0)} mm); place the driver and the resistor at the gate."
        if kind == "vias":
            return f"gate path of {e.get('entry')} changes layer {v.measured} times (limit {v.limit}); keep it on one layer."
        return f"gate path of {e.get('entry')} narrows to {fmt_mm(v.measured)} mm (limit {fmt_mm(v.limit or 0)} mm); widen it."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [
            FixAction(
                "reroute_hint", {"net": str(v.extra.get("net", "")), "change": str(v.extra.get("kind", ""))}
            )
        ]


def _hops(
    static: BoardStatic,
    intent: Mapping[str, Any],
    gate: Mapping[str, Any],
    src: PadRef,
    dst: PadRef,
    ctx: RuleContext,
    eid: str,
    g: int,
) -> list[tuple[str, PadRef, PadRef]] | None:
    """``(net, from pad, to pad)`` pieces of the gate path: one piece, or two around the series resistor."""
    n_src = static.footprints[src.fp].pads[src.pad].net
    n_dst = static.footprints[dst.fp].pads[dst.pad].net
    if n_src is None or n_dst is None:
        ctx.unknown(f"{RULE_ID}:no_net", f"{SECTION}/{eid}: gate {g}: a pin is on no net")
        return None
    if not gate.get("resistor"):
        if n_src != n_dst:
            ctx.unknown(
                f"{RULE_ID}:not_connected",
                f"{SECTION}/{eid}: gate {g}: the driver pin and the gate pad are on different nets and no resistor is named",
            )
            return None
        return [(n_src, src, dst)]
    row = resolve_token(static, intent, str(gate["resistor"]))
    if row is None:
        ctx.unknown(
            f"{RULE_ID}:token",
            f"{SECTION}/{eid}: gate {g}: resistor {gate['resistor']!r} names no single part",
        )
        return None
    pads = static.footprints[row].pads
    a = next((PadRef(row, i) for i, p in enumerate(pads) if p.net == n_src and p.number), None)
    b = next((PadRef(row, i) for i, p in enumerate(pads) if p.net == n_dst and p.number), None)
    if a is None or b is None or n_src == n_dst:
        ctx.unknown(
            f"{RULE_ID}:resistor",
            f"{SECTION}/{eid}: gate {g}: the resistor does not join the driver net to the gate net",
        )
        return None
    return [(n_src, src, a), (n_dst, b, dst)]


REGISTRY.register(PwrGateRoute())
