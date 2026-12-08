"""MS-PIN-GND: the ground pins of a converter land where its datasheet says.

The intent's ``data_converters`` entry carries the datasheet's ``ground_pin_policy``:

* ``all_to_analog``: every ground pin (AGND and DGND alike) goes to the analog ground. With
  ``analog_ground_nets`` (or the analog-role domain of a ``ground_domains`` entry) a pin on any other net is
  a finding; without them all ground pins must at least share one net (a pin off the common net is a
  finding).
* ``split``: pins named like an analog ground (AGND, REFGND, ...) go to the analog nets, pins named like a
  digital ground (DGND, ...) to the digital nets.

On a routed board the ground pins that share a net must also share copper: a pin in a separate piece of the
net (an island) is a finding. A pin can be exempted per instance (``exempt``).

Netlist-level plus copper: placement moves change neither, so ``delta_cost`` is zero.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._prox import as_map
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import group_key, part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "MS-PIN-GND"

PARAMS: Mapping[str, Param] = {
    "exempt": Param(
        False,
        "none",
        "per-instance exemption: this ground pin is meant to differ from the policy",
        keys=frozenset({"pin", "part", "group"}),
        board=False,
    ),
}
_ANALOG_NAME = re.compile(r"^(A|REF|S)GND|^AGND|^REFGND", re.IGNORECASE)
_DIGITAL_NAME = re.compile(r"^DGND|^PGND|^IOGND", re.IGNORECASE)


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int]:
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    domains = mx.read_ground_domains(static, intent, mx.quiet(ctx), RULE_ID)
    dom_a = sorted({n for d in domains for n in d.role_nets("analog")})
    dom_d = sorted({n for d in domains for n in d.role_nets("digital")})
    found: list[Violation] = []
    checked = 0

    def add(c: mx.Converter, pad: PadRef, problem: str, detail: str) -> None:
        fp = static.footprints[pad.fp]
        net = mx.net_of(static, pad)
        keys = (pin_key(fp, pad.pad), part_key(fp), group_key(f"data_converters/{c.id}"))
        if ctx.limit_for("exempt", PARAMS, keys).value:
            return
        found.append(
            Violation(
                RULE_ID,
                (fp.key,),
                (fp.ref,),
                f"{c.id}|{mx.pad_name(static, pad)}|{problem}",
                1,
                0,
                "count",
                mx.pad_at(static, placement, pad),
                cost=1.0,
                nets=(net,) if net else (),
                pins=(mx.pad_name(static, pad),),
                extra={
                    "converter": c.id,
                    "pin": mx.pad_name(static, pad),
                    "problem": problem,
                    "detail": detail,
                },
            )
        )

    for c in mx.read_converters(static, intent, ctx, RULE_ID):
        if c.policy is None or not c.ground:
            continue
        pads = [p for p in c.ground if mx.net_of(static, p) is not None]
        if not pads:
            continue
        checked += 1
        a_nets = set(c.analog_ground_nets) or set(dom_a)
        d_nets = set(c.digital_ground_nets) or set(dom_d)
        if c.policy == "all_to_analog":
            if a_nets:
                for p in pads:
                    if mx.net_of(static, p) not in a_nets:
                        add(
                            c, p, "wrong_net", f"on {mx.net_of(static, p)}, analog ground is {sorted(a_nets)}"
                        )
            else:
                counts: dict[str, int] = {}
                for p in pads:
                    counts[str(mx.net_of(static, p))] = counts.get(str(mx.net_of(static, p)), 0) + 1
                main = min(counts, key=lambda n: (-counts[n], n))
                for p in pads:
                    if mx.net_of(static, p) != main:
                        add(
                            c,
                            p,
                            "wrong_net",
                            f"on {mx.net_of(static, p)}, the other ground pins are on {main}",
                        )
        else:
            if not a_nets or not d_nets:
                ctx.unknown(
                    f"{RULE_ID}:nets",
                    f"{c.id}: policy split needs analog_ground_nets and digital_ground_nets (or role "
                    f"domains)",
                )
                continue
            for p in pads:
                fn = static.footprints[p.fp].pads[p.pad].pinfunction or ""
                net = mx.net_of(static, p)
                if _ANALOG_NAME.match(fn) and net not in a_nets:
                    add(c, p, "wrong_net", f"analog-named pin on {net}, analog ground is {sorted(a_nets)}")
                elif _DIGITAL_NAME.match(fn) and net not in d_nets:
                    add(c, p, "wrong_net", f"digital-named pin on {net}, digital ground is {sorted(d_nets)}")
        # pins on one net must be in one piece of copper (only meaningful when the net is routed at all)
        by_net: dict[str, list[PadRef]] = {}
        for p in pads:
            by_net.setdefault(str(mx.net_of(static, p)), []).append(p)
        for net, ps in sorted(by_net.items()):
            if len(ps) < 2 or not (routing.tracks or routing.zones or routing.vias):
                continue
            graph = model.net(net)
            if graph.routing_state() == "unrouted":
                continue
            for p in ps[1:]:
                if not graph.connected(ps[0], p):
                    add(c, p, "island", f"not connected by copper to {mx.pad_name(static, ps[0])}")
    return found, checked


class MsPinGnd(RoutingOnly):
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
        found, checked = _evaluate(static, placement, routing, intent, ctx)
        if checked == 0:
            ctx.not_applicable("needs a data_converters entry with ground_pin_policy and ground pins on nets")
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
        """Instances are the converters with a ground pin policy."""
        _, checked = _evaluate(static, placement, routing, intent, ctx)
        return checked, len({as_map(v.extra).get("converter") for v in violations})

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        if e.get("problem") == "island":
            return f"{e.get('pin')} is in a separate piece of its ground net: {e.get('detail')}."
        return (
            f"{e.get('pin')} breaks the datasheet ground policy of {e.get('converter')}: {e.get('detail')}."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        return [
            FixAction(
                "reroute_hint",
                {"net": v.nets[0] if v.nets else "", "pin": str(e.get("pin", "")), "start": ""},
            )
        ]


REGISTRY.register(MsPinGnd())
