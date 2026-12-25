# ruff: noqa: E501
"""STACK-REF: every layer that carries a controlled-impedance or high-speed net has a solid reference.

The layers next to a signal layer decide where its return current flows. For each copper layer that carries
at least ``min_run_mm`` of a judged net the rule looks at the two layers beside it:

* ``no_reference``: neither neighbour is a solid plane (plane pours covering at least ``min_ref_coverage`` of
  the outline). Two signal layers next to each other are accepted when each neighbour carries routed copper
  and the two layers run in orthogonal directions (the length-weighted share of copper in the dominant
  direction is at least ``orthogonal_share`` on both); a neighbour with no routed copper and no plane is not
  a reference;
* ``power_reference``: the qualifying plane beside the layer belongs only to non-ground nets (a supply
  plane). Return current then flows through the decoupling network, not the plane; a ground plane on one
  side is enough to pass.

A plane zone that is hatched or has no fill leaves the layer unknown, not a finding. Judged nets: nets of an
approved ``net_classes`` entry that sets an impedance target or the kind ``high_speed``, and nets an approved
``net_signals`` record gives an edge of at most ``scope_max_rise_ps``; ``scope`` ``classified`` adds what
RET-VIA judges (fast-signal names, differential pair candidates, clock classes).

Layer stacking, not placement: routing-stage, SOFT, ``delta_cost`` is zero. Moves do not change copper.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import isqrt
from typing import Any, Final

from copperlint.copper import CopperModel
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin._delay import model_of
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, as_map
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._signal import SCOPE_MAX_RISE_PARAM, record_scope
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "STACK-REF"

PARAMS: Mapping[str, Param] = {
    "min_run_mm": Param(
        2.0,
        "mm",
        "heuristic: a layer carrying less of the judged nets than this (breakouts, pad entries) is not judged",
        minimum=0.0,
    ),
    "min_ref_coverage": Param(
        0.5,
        "ratio",
        "provisional default, as RET-VIA: a layer is a reference plane if its plane pours cover at least "
        "this share of the board outline area",
        minimum=0.0,
    ),
    "orthogonal_share": Param(
        0.7,
        "ratio",
        "heuristic: two adjacent signal layers count as orthogonal when this share of the copper length of "
        "one runs horizontally and this share of the other runs vertically",
        minimum=0.5,
    ),
    "power_reference": Param(
        "flag",
        "text",
        "heuristic: flag judged copper whose only adjacent plane is a supply plane (return current then goes "
        "through the decoupling capacitors); allow turns the check off for boards that reference supply "
        "planes by design",
        choices=("flag", "allow"),
    ),
    "scope": Param(
        "controlled",
        "text",
        "provisional default: controlled = nets of an approved net class with an impedance target or the "
        "kind high_speed; classified = also the fast-signal, pair and clock nets RET-VIA judges",
        choices=("controlled", "classified"),
    ),
    "scope_max_rise_ps": SCOPE_MAX_RISE_PARAM,
}


@dataclass(frozen=True, slots=True)
class _Finding:
    layer: str
    kind: str
    nets: tuple[str, ...]
    length: int
    at: tuple[int, int]
    detail: str


def _controlled(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, plane: frozenset[str], mode: str
) -> frozenset[str]:
    known = {n.name for n in static.nets}
    out: set[str] = set()
    for e in approved(intent, "net_classes"):
        if (
            e.get("impedance_ohm") is not None
            or e.get("diff_impedance_ohm") is not None
            or (e.get("kind") == "high_speed")
        ):
            out.update(str(n) for n in as_list(e.get("nets")) if str(n) in known)
    if mode == "classified":
        out.update(rc.scope_nets(static, intent, ctx, plane, "classified"))
    out.update(record_scope(static, intent, ctx, float(ctx.param("scope_max_rise_ps", PARAMS))))
    return frozenset(out - plane)


def _scope(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> frozenset[str]:
    """The nets the rule judges. The one definition: the rule's run and the router's prices both read it."""
    return _controlled(static, intent, ctx, rc.plane_nets(ctx, static), str(ctx.param("scope", PARAMS)))


def judged_nets(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[str]:
    """Sorted names of the nets this rule judges, as its own run picks them: the router prices only these."""
    return sorted(_scope(static, intent, ctx))


def _length(a: tuple[int, int], b: tuple[int, int]) -> int:
    return isqrt((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2)


@dataclass(frozen=True, slots=True)
class _Copper:
    judged: dict[str, dict[str, int]]
    """Layer to net to routed length of the judged nets."""
    horizontal: dict[str, int]
    """Layer to length of copper (all nets) that runs closer to the x axis."""
    total: dict[str, int]
    longest: dict[str, tuple[int, tuple[int, int]]]


def _scan(routing: Routing, nets: frozenset[str]) -> _Copper:
    judged: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    horiz: dict[str, int] = defaultdict(int)
    total: dict[str, int] = defaultdict(int)
    longest: dict[str, tuple[int, tuple[int, int]]] = {}
    for item in (*routing.tracks, *routing.arcs):
        ln = _length(item.start, item.end)
        if ln == 0:
            continue
        total[item.layer] += ln
        if abs(item.end[0] - item.start[0]) >= abs(item.end[1] - item.start[1]):
            horiz[item.layer] += ln
        if item.net in nets:
            judged[item.layer][str(item.net)] += ln
            mid = ((item.start[0] + item.end[0]) // 2, (item.start[1] + item.end[1]) // 2)
            if item.layer not in longest or ln > longest[item.layer][0]:
                longest[item.layer] = (ln, mid)
    return _Copper({k: dict(v) for k, v in judged.items()}, dict(horiz), dict(total), longest)


def _orthogonal(c: _Copper, a: str, b: str, share: Fraction) -> bool:
    ta, tb = c.total.get(a, 0), c.total.get(b, 0)
    if ta == 0 or tb == 0:
        return False
    ha = Fraction(c.horizontal.get(a, 0), ta)
    hb = Fraction(c.horizontal.get(b, 0), tb)
    return (ha >= share and hb <= 1 - share) or (hb >= share and ha <= 1 - share)


def _analyse(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[_Finding], int] | None:
    plane = rc.plane_nets(ctx, static)
    nets = _scope(static, intent, ctx)
    if not nets:
        ctx.not_applicable("no approved net class sets an impedance target or kind high_speed")
        return None
    cm: CopperModel = model_of(ctx, plane, static, placement, routing)
    if len(cm.layers) < 2:
        ctx.not_applicable("single copper layer")
        return None
    copper = _scan(routing, nets)
    if not copper.judged:
        ctx.not_applicable("the judged nets have no routed copper")
        return None
    kinds = rc.net_kinds(ctx)
    min_cov = Fraction(str(float(ctx.param("min_ref_coverage", PARAMS))))
    share = Fraction(str(float(ctx.param("orthogonal_share", PARAMS))))
    min_run = mm_to_nm(float(ctx.param("min_run_mm", PARAMS)))
    power_flag = str(ctx.param("power_reference", PARAMS)) == "flag"
    found: list[_Finding] = []
    judged = 0
    order: dict[str, int] = {name: i for i, name in enumerate(cm.layers)}
    names: list[str] = sorted(copper.judged, key=lambda n: order.get(n, 0))
    for layer_name in names:
        li = cm.layer_of(layer_name)
        by_net = copper.judged[layer_name]
        length = sum(by_net.values())
        if li is None or length < min_run:
            continue
        layer_nets = tuple(sorted(by_net))
        at = copper.longest[layer_name][1]
        adjacent = cm.adjacent_layers(li)
        if any(cm.ref_unknown(c, plane) for c in adjacent):
            ctx.unknown(
                f"{RULE_ID}:ref_unknown",
                f"{layer_name}: an adjacent plane zone is hatched or has no fill; ask to refill it",
            )
            continue
        qual, _ = rc.reference_layers(cm, li, min_cov, plane)
        judged += 1
        if not qual:
            others = [cm.layers[c] for c in adjacent]
            if others and all(_orthogonal(copper, layer_name, o, share) for o in others):
                continue
            found.append(
                _Finding(
                    layer_name,
                    "no_reference",
                    layer_nets,
                    length,
                    at,
                    "no adjacent layer is a solid plane (" + ", ".join(others) + ") and the neighbours "
                    "are not all orthogonal routing layers",
                )
            )
            continue
        if not power_flag:
            continue
        ground_ref = False
        refnets: set[str] = set()
        for c in qual:
            for isl in cm.plane_islands(c, plane):
                if isl.net is None:
                    continue
                refnets.add(isl.net)
                if kinds.get(isl.net) == "ground":
                    ground_ref = True
        if not ground_ref and refnets:
            found.append(
                _Finding(
                    layer_name,
                    "power_reference",
                    layer_nets,
                    length,
                    at,
                    "the adjacent plane carries " + ", ".join(sorted(refnets)) + ", not a ground net",
                )
            )
    return found, judged


class StackRef(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 2
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks", "zones"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        got = _analyse(static, placement, routing, intent, ctx)
        if got is None:
            return []
        limit = mm_to_nm(float(ctx.param("min_run_mm", PARAMS)))
        return [
            Violation(
                RULE_ID,
                (),
                (),
                f"{f.layer}|{f.kind}",
                f.length,
                limit,
                "mm",
                f.at,
                cost=1.0,
                nets=f.nets,
                extra={"layer": f.layer, "kind": f.kind, "detail": f.detail, "length_mm": nm_to_mm(f.length)},
            )
            for f in got[0]
        ]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        got = _analyse(static, placement, routing, intent, ctx)
        return (0, 0) if got is None else (got[1], len(violations))

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        what = (
            "has no solid reference plane"
            if e.get("kind") == "no_reference"
            else "is referenced to a supply plane"
        )
        return (
            f"{e.get('layer')} carries {e.get('length_mm', 0):.1f} mm of {', '.join(v.nets)} and {what}: "
            f"{e.get('detail')}. Move the nets to a layer beside a ground plane, or change the stack-up."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(StackRef())
