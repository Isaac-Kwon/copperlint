"""PSU-AN-FILTER: an analog supply filter filters, and its loads sit behind it.

A series filter (ferrite bead, resistor or inductor with capacitors) between a noisy rail and a clean rail
only works when nothing connects the two rails around it and the sensitive loads take power from the clean
side. For every ``filters`` entry of kind ``psu_filter`` (``element``, ``raw_net``, ``clean_net``, ``loads``)
the rule reports:

* ``same_net``: raw and clean rail are one net, so the element filters nothing;
* ``element``: the element does not connect the raw net to the clean net;
* ``bypass``: another part that is not a capacitor (a jumper, a 0 ohm link, a second bead) also joins the two
  rails;
* ``load_side``: a declared load pin is not on the clean net;
* ``clean_cap``: no capacitor sits on the clean net.

Netlist only: no numbers, no copper, no placement. Distances of the capacitors to the loads are
PROX-DECAP's business.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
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
from copperlint.rules.builtin import _netlist as nl
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.registry import REGISTRY

RULE_ID = "PSU-AN-FILTER"
SECTION = "filters"
CHECKS = ("same_net", "element", "bypass", "load_side", "clean_cap")
_CAP = re.compile(r"^C[A-Za-z_]*\d")

PARAMS: Mapping[str, Param] = {}
"""No numbers: every judgment is a net or a pin the intent declares. The filter topology follows ADI
AN-1141 (a precision ADC supplied through an LC stage and a bead plus decoupling capacitor) and AN-1368
(a ferrite bead in series with the rail, capacitors on both sides)."""


def _evaluate(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    resolver = px.Resolver(static, intent)
    found: list[Violation] = []
    checked = 0
    entries = 0
    for e in approved(intent, SECTION):
        if e.get("kind") != "psu_filter":
            continue
        eid = str(e.get("id", ""))
        raw, clean = str(e.get("raw_net", "")), str(e.get("clean_net", ""))
        element = resolver.row_of_token(str(e.get("element", "")))
        if element is None or raw not in static.net_index or clean not in static.net_index:
            ctx.unknown(
                f"{RULE_ID}:input_missing", f"filters entry {eid}: element or a net is not on the board"
            )
            continue
        entries += 1
        efp = static.footprints[element]
        at = nl.part_point(placement, element)

        def add(
            check: str,
            detail: str,
            row: int = element,
            *,
            eid: str = eid,
            raw: str = raw,
            clean: str = clean,
            **extra: object,
        ) -> None:
            fp = static.footprints[row]
            found.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    f"{eid}|{check}" + (f"|{extra['pin']}" if "pin" in extra else ""),
                    1,
                    0,
                    "count",
                    nl.part_point(placement, row),
                    cost=1.0,
                    nets=(raw, clean),
                    extra={
                        "entry": eid,
                        "check": check,
                        "detail": detail,
                        "raw": raw,
                        "clean": clean,
                        **extra,
                    },  # type: ignore[arg-type]
                )
            )

        del at
        checked += 1
        if raw == clean:
            add("same_net", f"{raw} is both the raw and the clean rail")
            continue
        checked += 1
        if not (px.pads_on_net(efp, raw) and px.pads_on_net(efp, clean)):
            add("element", f"{efp.ref} does not connect {raw} to {clean}")
        joined = [
            row
            for row, fp in enumerate(static.footprints)
            if row != element
            and not _CAP.match(fp.ref)
            and px.pads_on_net(fp, raw)
            and px.pads_on_net(fp, clean)
        ]
        checked += max(1, len(joined))
        for row in joined:
            add("bypass", f"{static.footprints[row].ref} also joins {raw} and {clean}", row)
        for tok in px.as_list(e.get("loads")):
            checked += 1
            hit = nl.pin_pad(static, resolver, str(tok))
            if hit is None:
                ctx.unknown(f"{RULE_ID}:pin_missing", f"filters entry {eid}: pin {tok} not found")
                continue
            if static.footprints[hit[0]].pads[hit[1]].net != clean:
                add("load_side", f"{tok} is not on {clean}", hit[0], pin=str(tok))
        checked += 1
        if not any(_CAP.match(fp.ref) and px.pads_on_net(fp, clean) for fp in static.footprints):
            add("clean_cap", f"no capacitor on {clean}")
    return found, checked, entries


class PsuAnFilter:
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
        before = len(ctx.unknowns)
        found, _, entries = _evaluate(static, placement, intent, ctx)
        if entries == 0 and len(ctx.unknowns) == before:
            ctx.not_applicable("no approved filters entry of kind psu_filter")
        return found

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return nl.NoState()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Zero: the findings read the netlist, which a move does not change."""
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state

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
        return f"supply filter {v.extra.get('raw')} -> {v.extra.get('clean')}: {v.extra.get('detail')}."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(PsuAnFilter())
