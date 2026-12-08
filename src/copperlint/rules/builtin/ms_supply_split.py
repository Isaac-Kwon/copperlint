# ruff: noqa: E501
"""MS-SUPPLY-SPLIT: a converter's analog and digital supplies are separate rails, decoupled and filtered as
the intent says.

For every approved ``data_converters`` entry that names ``analog_supply_pins`` and ``digital_supply_pins``
the rule reports, from the netlist alone:

* ``shared_rail``: an analog and a digital supply pin sit on one net. Judged only when the entry says
  ``supply: split`` (the data sheet asks for separate supplies); many converters allow one rail, so
  silence is not a request;
* ``no_decap``: a supply rail of the converter has no capacitor to a ground net;
* ``unfiltered``: the entry says how the analog rail is cut off (``analog_supply_filter``: ``bead``, ``ldo``
  or ``either``) and no such part is found: ``bead`` is a two-pad resistor, ferrite or inductor between the
  rail and another power net, ``ldo`` an IC whose output-named pin is on the rail with an input on another
  power net.

Without ``analog_supply_filter`` no filter is judged: the data sheets differ (a ferrite bead, an LDO, or a
separate regulator) and the rule does not guess. Distances of the capacitors are PROX-DECAP's business.
The part-by-part check of a declared filter element (bypass links, load side) is PSU-AN-FILTER's.

Source: TI ADC128S022 data sheet (SNAS334F, layout guidelines): "do not use the same supply for the
ADC128S022 that is used for digital logic". The data sheet decides single versus split supply, so the entry's
``supply`` field, not a default, switches the first check on.

Netlist only: placement moves change nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _netlist as nl
from copperlint.rules.builtin._prox import as_map, facts_nets, pad_centre
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.registry import REGISTRY

RULE_ID = "MS-SUPPLY-SPLIT"
CHECKS = ("shared_rail", "no_decap", "unfiltered")
PARAMS: Mapping[str, Param] = {}
"""No numbers: every judgment is a net, a part kind or a pin the intent declares."""

_SERIES = re.compile(r"^(R|FB|L)[A-Za-z]*\d", re.IGNORECASE)
_OUT_PIN = re.compile(r"^(V?OUT\d*|OUTPUT|VO)$", re.IGNORECASE)


def _net(static: BoardStatic, ref: PadRef) -> str | None:
    return static.footprints[ref.fp].pads[ref.pad].net


def _has_decap(static: BoardStatic, roles: Mapping[str, str], kinds: Mapping[str, str], net: str) -> bool:
    for fp in static.footprints:
        if not mx.is_capacitor(fp.ref, roles.get(fp.key)):
            continue
        nets = {p.net for p in fp.pads if p.net is not None}
        if net in nets and any(kinds.get(n) == "ground" for n in nets if n != net):
            return True
    return False


def _bead_found(static: BoardStatic, kinds: Mapping[str, str], rail: str) -> bool:
    for fp in static.footprints:
        if not _SERIES.match(fp.ref):
            continue
        nets = [p.net for p in fp.pads if p.net is not None]
        if len(nets) == 2 and rail in nets:
            other = nets[0] if nets[1] == rail else nets[1]
            if other != rail and kinds.get(other) == "power":
                return True
    return False


def _ldo_found(
    static: BoardStatic, roles: Mapping[str, str], kinds: Mapping[str, str], rail: str, skip: int
) -> bool:
    for row, fp in enumerate(static.footprints):
        if row == skip or roles.get(fp.key) != "ic":
            continue
        out = any(p.net == rail and p.pinfunction and _OUT_PIN.match(p.pinfunction) for p in fp.pads)
        inp = any(p.net not in (None, rail) and kinds.get(p.net or "") == "power" for p in fp.pads)
        if out and inp:
            return True
    return False


def _evaluate(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    roles = mx.roles_of(ctx.facts)
    kinds = facts_nets(ctx.facts)
    pose = poses(placement)
    found: list[Violation] = []
    checked = 0
    entries = 0
    for c in mx.read_converters(static, intent, ctx, RULE_ID):
        if not (c.analog_supply and c.digital_supply):
            continue
        entries += 1
        fp = static.footprints[c.row]
        analog = sorted({n for r in c.analog_supply if (n := _net(static, r)) is not None})
        digital = sorted({n for r in c.digital_supply if (n := _net(static, r)) is not None})
        at = pad_centre(fp, c.analog_supply[0].pad, pose[c.row])

        def add(check: str, net: str, detail: str, c: mx.Converter = c, at: tuple[int, int] = at) -> None:
            found.append(
                Violation(
                    RULE_ID,
                    (static.footprints[c.row].key,),
                    (static.footprints[c.row].ref,),
                    f"{c.id}|{check}|{net}",
                    1,
                    0,
                    "count",
                    at,
                    cost=1.0,
                    nets=(net,),
                    extra={"converter": c.id, "check": check, "net": net, "detail": detail},
                )
            )

        checked += 1
        if c.supply == "split":
            for n in sorted(set(analog) & set(digital)):
                add("shared_rail", n, f"{n} feeds both analog and digital supply pins of {fp.ref}")
        for net in sorted(set(analog) | set(digital)):
            checked += 1
            if sum(p.net == net for f in static.footprints for p in f.pads) < 2:
                continue  # a supply pin alone on its net is no rail: an ERC matter, not a missing capacitor
            if kinds and not _has_decap(static, roles, kinds, net):
                add("no_decap", net, f"no capacitor from {net} to a ground net")
        if c.analog_supply_filter is not None:
            for net in analog:
                checked += 1
                bead = _bead_found(static, kinds, net)
                ldo = _ldo_found(static, roles, kinds, net, c.row)
                ok = {"bead": bead, "ldo": ldo, "either": bead or ldo}[c.analog_supply_filter]
                if not ok:
                    add(
                        "unfiltered",
                        net,
                        f"no {c.analog_supply_filter} part cuts {net} off from the other rails",
                    )
    return found, checked, entries


class MsSupplySplit(nl.NetlistOnly):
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
        found, _, entries = _evaluate(static, placement, intent, ctx)
        if entries == 0:
            ctx.not_applicable(
                "no approved data_converters entry names both analog_supply_pins and digital_supply_pins"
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
        _, checked, _ = _evaluate(static, placement, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        return f"converter {e.get('converter')}: {e.get('detail')}."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(MsSupplySplit())
