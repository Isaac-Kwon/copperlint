"""STUB: no branches or via stubs on high-speed nets.

For every scope net that is fully routed the rule takes the trunk (the shortest copper path between the two
pads that are furthest apart by copper) and reports:

* a branch: copper that hangs off the trunk and ends at a pad or in the air, longer than the limit;
* a loop: a second route that leaves and rejoins the trunk (counted, one finding each);
* a via stub: the unused barrel of a trunk via beyond the layers the signal uses, longer than the limit.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule at
its start value. Back-drilling is not modelled; the hint says so.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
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
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._prox import as_list, fmt_mm
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "STUB"
MAX_PADS = 24

PARAMS: Mapping[str, Param] = {
    "max_branch_mm": Param(
        2.5,
        "mm",
        "provisional default; rule of thumb: a stub's delay stays below a tenth of the rise time, 2.5 mm is "
        "about 16 ps on FR-4",
        minimum=0.0,
        keys=frozenset({"net"}),
        stricter="lower",
    ),
    "max_via_stub_mm": Param(
        1.0,
        "mm",
        "provisional default; 40 of 40 via stubs on the public corpus are 0.5 to 1.1 mm (4-layer boards), "
        "so only longer ones are reported",
        minimum=0.0,
        keys=frozenset({"net"}),
        stricter="lower",
    ),
    "report_loops": Param(
        0,
        "flag",
        "provisional default: off; 42 loops on 15 public boards were mostly parallel pours and duplicate "
        "pads, set to 1 to report them",
        minimum=0.0,
    ),
    "pad_exempt_mm": Param(
        0.5, "mm", "provisional default: a pad this close to the trunk is in line, not a stub", minimum=0.0
    ),
}

# Names of nets that carry fast edges: clocks, USB, Ethernet, MIPI, SD / QSPI, LVDS. Provisional.
_HS_NAME = re.compile(
    r"(?:^|[/_.\-])(?:\w*CLK\w*|SCK|SCLK|MCLK|BCLK|XTAL\d?|USB_?D[PM+\-]?|D[PM]|ETH\w*|RMII\w*|RGMII\w*|MDI\w*"
    r"|MIPI\w*|CSI\w*|DSI\w*|SDIO\w*|QSPI\w*|LVDS\w*|TMDS\w*|HDMI\w*|PCIE\w*|SATA\w*)(?:[_.\-]|\d|$)",
    re.IGNORECASE,
)
_HS_CLASSES = frozenset({"high_speed", "clock"})


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


@dataclass(frozen=True, slots=True)
class _Checked:
    net: str
    fired: bool


def _scope(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[str]:
    """Scope nets, sorted: signal nets with a fast-signal name, facts diff-pair candidates, and the nets of
    approved intent classes of kind high_speed or clock (and approved intent pairs)."""
    names = {n.name for n in static.nets}
    kinds = {str(n.get("name")): str(n.get("kind")) for n in as_list(ctx.facts.get("nets"))}
    chosen = {n for n in names if _HS_NAME.search(n)}
    for cand in as_list(ctx.facts.get("diff_pair_candidates")):
        c = as_map(cand)
        chosen.update(x for x in (str(c.get("p")), str(c.get("n"))) if x in names)
    for entry in approved(intent, "net_classes"):
        if entry.get("kind") in _HS_CLASSES:
            chosen.update(str(x) for x in as_list(entry.get("nets")) if str(x) in names)
    for entry in approved(intent, "diff_pairs"):
        chosen.update(x for x in (str(entry.get("p")), str(entry.get("n"))) if x in names)
    return sorted(n for n in chosen if kinds.get(n, "signal") == "signal")


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 0 else 1_000_000)


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], list[_Checked], int]:
    model = pp.copper_of(ctx, static, placement, routing)
    scope = _scope(static, intent, ctx)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    exempt = mm_to_nm(float(ctx.param("pad_exempt_mm", PARAMS)))
    loops = int(ctx.param("report_loops", PARAMS)) != 0
    found: list[Violation] = []
    checked: list[_Checked] = []
    warned_z = False
    for net in scope:
        pads = model.net_pads(net)
        if len({r.fp for r in pads}) < 2:
            continue
        if len(pads) > MAX_PADS:
            ctx.unknown(f"{RULE_ID}:many_pads", f"{net} has {len(pads)} pads; not judged")
            continue
        graph = model.net(net)
        if not graph.is_fully_routed():
            ctx.unknown(f"{RULE_ID}:unrouted", f"{net} is not fully routed")
            continue
        trunk = pp.diameter(graph, pads)
        if trunk is None:
            ctx.unknown(f"{RULE_ID}:unrouted", f"{net} is not fully routed")
            continue
        mine: list[Violation] = []
        branch_ref = ctx.limit_for("max_branch_mm", PARAMS, (net_key(net),))
        via_ref = ctx.limit_for("max_via_stub_mm", PARAMS, (net_key(net),))
        max_branch = mm_to_nm(float(branch_ref.value))
        max_via = mm_to_nm(float(via_ref.value))
        for b in graph.branches(trunk):
            if b.kind == "loop" and not loops:
                continue
            if b.kind == "loop":
                at = graph.point(b.attach[0])
                mine.append(
                    Violation(
                        RULE_ID,
                        (),
                        (),
                        f"{net}|loop|{graph.nid[b.attach[0]]}",
                        1,
                        0,
                        "count",
                        at,
                        cost=1.0,
                        nets=(net,),
                        extra={"kind": "loop", "net": net, "length": b.length},
                    )
                )
                continue
            if b.length <= max_branch or b.length <= exempt:
                continue
            if b.end_pad is not None and b.end_pad.fp in (trunk.src.fp, trunk.dst.fp):
                continue  # a second pad of a trunk-end part (USB-C A/B rows) is the same terminal
            ids: tuple[str, ...] = ()
            refs: tuple[str, ...] = ()
            pins: tuple[str, ...] = ()
            end = graph.nid[b.end_node]
            if b.end_pad is not None:
                fp = static.footprints[b.end_pad.fp]
                ids, refs = (fp.key,), (fp.ref,)
                pins = (f"{fp.ref}.{fp.pads[b.end_pad.pad].number}",)
                end = pins[0]
            mine.append(
                Violation(
                    RULE_ID,
                    ids,
                    refs,
                    f"{net}|{b.kind}|{end}|{graph.nid[b.attach[0]]}",
                    b.length,
                    max_branch,
                    "mm",
                    graph.point(b.attach[0]),
                    cost=_cost(b.length, max_branch),
                    nets=(net,),
                    pins=pins,
                    extra={"kind": b.kind, "net": net, "target": end},
                    limit_ref=branch_ref,
                )
            )
        for vs in graph.via_stubs(trunk):
            via = model.via_by_id(vs.via)
            if via is None:
                continue
            if model.z_default and not warned_z:
                ctx.unknown(
                    f"{RULE_ID}:stackup_default", "no stack-up in the file; via stubs use default spacing"
                )
                warned_z = True
            if vs.length > max_via:
                mine.append(
                    Violation(
                        RULE_ID,
                        (),
                        (),
                        f"{net}|via|{vs.via}",
                        vs.length,
                        max_via,
                        "mm",
                        via.at,
                        cost=_cost(vs.length, max_via),
                        nets=(net,),
                        extra={"kind": "via", "net": net, "layers": f"{via.layers[0]}-{via.layers[1]}"},
                        limit_ref=via_ref,
                    )
                )
        found.extend(mine)
        checked.append(_Checked(net, bool(mine)))
    return found, checked, len(scope)


class Stub:
    id = RULE_ID
    holds_routing = True  # delta_cost holds copper-dependent findings at their start value
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found, _, scope = _evaluate(static, placement, routing, intent, ctx)
        if scope == 0:
            ctx.not_applicable("no high-speed nets (by name, diff pair or intent class)")
        return found

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return _Empty()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Zero: a placement move does not move copper, so the cost stays at its start value."""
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
        """Instances are the fully routed scope nets; a net fired when it has any finding."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return len(checked), sum(1 for c in checked if c.fired)

    def hint(self, v: Violation) -> str:
        e = v.extra
        net, kind = e.get("net"), e.get("kind")
        if kind == "via":
            return (
                f"{net}: a via leaves a {fmt_mm(v.measured)} mm barrel stub "
                f"(limit {fmt_mm(v.limit or 0)} mm); "
                "route on the outer layers, or back-drill (not modelled here)."
            )
        if kind == "loop":
            return f"{net} has a second route that rejoins the trunk; remove one of the two."
        where = f"to {e.get('target')}" if kind == "branch" else "that ends in the air"
        return (
            f"{net} has a {fmt_mm(v.measured)} mm branch {where} (limit {fmt_mm(v.limit or 0)} mm); "
            "route the trunk through the pad (fly-by) or move the part to the end of the net."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        net = str(v.extra.get("net", ""))
        kind = str(v.extra.get("kind", ""))
        if kind == "via":
            return [FixAction("change_layer", {"net": net})]
        change = {"loop": "remove_route", "dead_end": "remove_stub"}.get(kind, "fly_by")
        return [FixAction("reroute_hint", {"net": net, "change": change})]


REGISTRY.register(Stub())
