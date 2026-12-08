"""GUARD-NET: the guard of a high-impedance node sits on the net the intent declares, driven as declared.

A guard only helps while it is at the potential of the node it guards (a driven guard) or at a ground the
node is referenced to (a ground guard). Plain GND under a driven-guard declaration, or a supply rail used as
a guard, leaks as much as no guard. Per ``guards`` entry that names a guard net and how it is driven:

* ``same_net``: the guard net is also a guarded net;
* ``not_ground``: ``drive: ground`` and the guard net is not a ground net (facts);
* ``on_rail``: ``drive: driven`` and the guard net is a ground or supply net (facts);
* ``driver_off_net``: ``drive: driven`` and a declared driver pin is neither on the guard net nor joined to
it by one two-pad series resistor (a buffer often drives its guard through a small resistor);
* ``no_driver``: ``drive: driven`` and the guard net holds none of the declared driver pins.

An entry with no ``drive`` or a driven guard with no ``drivers`` is listed as an unknown (a required input,
never guessed). The rule reads the netlist only: no copper and no placement.
"""

from __future__ import annotations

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

RULE_ID = "GUARD-NET"
SECTION = "guards"
CHECKS = ("same_net", "not_ground", "on_rail", "driver_off_net", "no_driver")

PARAMS: Mapping[str, Param] = {}
"""No numbers: every judgment is a net or a pin the intent declares."""


def _evaluate(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    kinds = px.facts_nets(ctx.facts)
    resolver = px.Resolver(static, intent)
    found: list[Violation] = []
    checked = 0
    entries = 0
    for e in approved(intent, SECTION):
        guard = e.get("guard")
        if guard is None:
            continue
        eid = str(e.get("id", ""))
        guard = str(guard)
        drive = e.get("drive")
        if drive not in ("ground", "driven"):
            ctx.unknown(
                f"{RULE_ID}:drive_required", f"guards entry {eid}: say whether the guard is ground or driven"
            )
            continue
        if guard not in static.net_index:
            ctx.unknown(f"{RULE_ID}:net_missing", f"guards entry {eid}: no net named {guard}")
            continue
        entries += 1
        guarded = [str(x) for x in px.as_list(e.get("guarded"))]
        kind = kinds.get(guard)
        at = nl.net_point(static, placement, guard)
        row = nl.net_part(static, guard)
        ids = () if row is None else (static.footprints[row].key,)
        refs = () if row is None else (static.footprints[row].ref,)

        def add(
            check: str,
            detail: str,
            *,
            ids: tuple[str, ...] = ids,
            refs: tuple[str, ...] = refs,
            eid: str = eid,
            guard: str = guard,
            at: tuple[int, int] = at,
            **extra: object,
        ) -> None:
            found.append(
                Violation(
                    RULE_ID,
                    ids,
                    refs,
                    f"{eid}|{check}" + (f"|{extra['pin']}" if "pin" in extra else ""),
                    1,
                    0,
                    "count",
                    at,
                    cost=1.0,
                    nets=(guard,),
                    extra={"entry": eid, "check": check, "guard": guard, "detail": detail, **extra},  # type: ignore[arg-type]
                )
            )

        checked += 1
        if guard in guarded:
            add("same_net", f"{guard} is both guard and guarded")
        if drive == "ground":
            checked += 1
            if kind is not None and kind != "ground":
                add("not_ground", f"{guard} is a {kind} net, not ground")
            continue
        checked += 1
        if kind in ("ground", "power"):
            add("on_rail", f"{guard} is a {kind} net")
        drivers = [str(x) for x in px.as_list(e.get("drivers"))]
        if not drivers:
            ctx.unknown(
                f"{RULE_ID}:drivers_required", f"guards entry {eid}: a driven guard needs its driver pins"
            )
            continue
        on_net = 0
        for tok in drivers:
            hit = nl.pin_pad(static, resolver, tok)
            checked += 1
            if hit is None:
                ctx.unknown(f"{RULE_ID}:pin_missing", f"guards entry {eid}: pin {tok} not found")
                continue
            pin_net = static.footprints[hit[0]].pads[hit[1]].net
            if pin_net == guard or nl.joined_by_resistor(static, pin_net, guard) is not None:
                on_net += 1  # a buffer output may reach its guard through one series resistor
            else:
                add("driver_off_net", f"{tok} is not on {guard}", pin=tok)
        if on_net == 0 and not any(
            f.extra.get("check") == "driver_off_net" and f.extra.get("entry") == eid for f in found
        ):
            add("no_driver", f"no driver pin is on {guard}")
    return found, checked, entries


class GuardNet:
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
            ctx.not_applicable("no approved guards entry declares a guard net and how it is driven")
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
        return f"guard {v.extra.get('guard')}: {v.extra.get('detail')}; fix the netlist or the guards entry."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(GuardNet())
