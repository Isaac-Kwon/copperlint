"""PSU-AN-ORDER: sensitive loads take their power after the filter, noisy loads before it.

An analog supply is usually a chain of rails: the noisy source, then a series stage (ferrite bead, resistor,
inductor or regulator), then the clean rail. The ``supply_chains`` entry lists the rails in that order
(``rails``, raw first) and the pins that must sit behind it (``sensitive_loads``) or must stay in front of
the cleanest rail (``noisy_loads``). The rule reports, from the netlist alone:

* ``link``: two neighbouring rails are joined by no part other than a capacitor, so the chain is not a chain
  (the part-by-part check of one filter element is PSU-AN-FILTER's);
* ``sensitive_early``: a sensitive load is on a rail of the chain that is not the last one: it takes power
  before the last stage;
* ``sensitive_off``: a sensitive load is on no rail of the chain;
* ``noisy_late``: a noisy load is on the last (cleanest) rail: it dumps its current behind the filter.

A noisy load on a net outside the chain is not judged: the entry does not say where it belongs.

Source: the order follows ADI AN-1141 and AN-1368 (precision analog parts behind an LC stage or a ferrite
bead; digital and switching loads on the unfiltered side). No numbers: every judgment is a rail or a pin the
intent declares, so the rule has no parameters.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _netlist as nl
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.registry import REGISTRY

RULE_ID = "PSU-AN-ORDER"
SECTION = "supply_chains"
CHECKS = ("link", "sensitive_early", "sensitive_off", "noisy_late")
PARAMS: Mapping[str, Param] = {}
_CAP = re.compile(r"^C[A-Za-z_]*\d")


def _joins(static: BoardStatic, a: str, b: str) -> bool:
    """A part that is not a capacitor has pads on both nets."""
    for fp in static.footprints:
        if px.pads_on_net(fp, a) and px.pads_on_net(fp, b) and not _CAP.match(fp.ref):
            return True
    return False


def _evaluate(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    resolver = px.Resolver(static, intent)
    pose = poses(placement)
    known = {n.name for n in static.nets}
    found: list[Violation] = []
    checked = 0
    entries = 0
    for n, e in enumerate(approved(intent, SECTION)):
        eid = str(e.get("id", f"chain{n}"))
        rails = [str(r) for r in px.as_list(e.get("rails"))]
        if len(rails) < 2 or any(r not in known for r in rails) or len(set(rails)) != len(rails):
            ctx.unknown(
                f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: rails must be two or more distinct board nets"
            )
            continue
        entries += 1
        at_net = nl.net_point(static, placement, rails[0])

        def add(
            check: str,
            detail: str,
            row: int | None = None,
            pin: str | None = None,
            eid: str = eid,
            rails: list[str] = rails,
            at_net: tuple[int, int] = at_net,
        ) -> None:
            if row is None:
                refs: tuple[str, ...] = ()
                keys: tuple[str, ...] = ()
                at = at_net
            else:
                fp = static.footprints[row]
                refs, keys = (fp.ref,), (fp.key,)
                at = (int(pose[row][0]), int(pose[row][1]))
            found.append(
                Violation(
                    RULE_ID,
                    keys,
                    refs,
                    f"{eid}|{check}" + (f"|{pin}" if pin else ""),
                    1,
                    0,
                    "count",
                    at,
                    cost=1.0,
                    nets=tuple(rails),
                    pins=(pin,) if pin else (),
                    extra={"entry": eid, "check": check, "detail": detail, "rails": list(rails)}
                    | ({"pin": pin} if pin else {}),
                )
            )

        for a, b in zip(rails, rails[1:], strict=False):
            checked += 1
            if not _joins(static, a, b):
                add("link", f"no part other than a capacitor joins {a} and {b}")
        index = {r: i for i, r in enumerate(rails)}
        last = len(rails) - 1
        for tok in px.as_list(e.get("sensitive_loads")):
            checked += 1
            hit = nl.pin_pad(static, resolver, str(tok))
            if hit is None:
                ctx.unknown(f"{RULE_ID}:pin_missing", f"{SECTION}/{eid}: pin {tok} not found")
                continue
            net = static.footprints[hit[0]].pads[hit[1]].net
            if net not in index:
                add("sensitive_off", f"{tok} is on {net}, not on a rail of the chain", hit[0], str(tok))
            elif index[net] != last:
                add(
                    "sensitive_early",
                    f"{tok} takes power from {net}, before the last stage ({rails[last]})",
                    hit[0],
                    str(tok),
                )
        for tok in px.as_list(e.get("noisy_loads")):
            checked += 1
            hit = nl.pin_pad(static, resolver, str(tok))
            if hit is None:
                ctx.unknown(f"{RULE_ID}:pin_missing", f"{SECTION}/{eid}: pin {tok} not found")
                continue
            if static.footprints[hit[0]].pads[hit[1]].net == rails[last]:
                add("noisy_late", f"{tok} loads the clean rail {rails[last]}", hit[0], str(tok))
    return found, checked, entries


class PsuAnOrder(nl.NetlistOnly):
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
            ctx.not_applicable("no approved supply_chains entry with two or more board rails")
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
        e = px.as_map(v.extra)
        return f"supply chain {e.get('entry')}: {e.get('detail')}."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(PsuAnOrder())
