"""TIMING-LEN: routed length and skew of matched groups, against limits the intent states.

Routing-stage and HARD. A matched group of the design intent may set ``max_length_mm`` (every item) and
``max_skew_mm`` (longest minus shortest item). Limits come from the intent only: a group that states
neither is not judged, and a board with no such group is not applicable. The length of a net is the
copper path between the two parts of it that are furthest apart; an item ``A+B`` is a chain through a
series part and adds both nets. A net that is not fully routed is an unknown, not a finding.

Differential-pair skew is left to DIFF-COUPLE, so one defect is not judged twice. Placement moves do not
move copper: ``delta_cost`` is zero and the rule holds its start value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel, PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "TIMING-LEN"
SECTION = "matched_groups"
MAX_PADS = 16

PARAMS: Mapping[str, Param] = {
    "max_length_mm": Param(
        0.0,
        "mm",
        "no default: 0 means the group states no maximum length; a group's own max_length_mm (or a limits "
        "entry on the group) sets it",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "max_skew_mm": Param(
        -1.0,
        "mm",
        "no default: -1 means the group states no skew limit; a group's own max_skew_mm (or a limits entry "
        "on the group) sets it",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class _Group:
    id: str
    items: tuple[str, ...]
    max_length: int | None
    max_skew: int | None
    length_ref: Limit
    skew_ref: Limit


@dataclass(frozen=True, slots=True)
class _Len:
    label: str
    length: int
    rows: tuple[int, int]
    """Footprint rows at the two ends."""
    at: tuple[int, int]


def _groups(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[_Group]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    out: list[_Group] = []
    for n, entry in enumerate(approved(intent, SECTION)):
        gid = str(entry.get("id", f"group{n}"))
        keys = (group_key(f"{SECTION}/{gid}"),)
        length_ref = ctx.limit_for("max_length_mm", PARAMS, keys)
        skew_ref = ctx.limit_for("max_skew_mm", PARAMS, keys)
        length = mm_to_nm(float(length_ref.value)) if float(length_ref.value) > 0 else None
        skew = mm_to_nm(float(skew_ref.value)) if float(skew_ref.value) >= 0 else None
        if length is None and skew is None:
            continue
        items = tuple(str(x) for x in as_list(entry.get("nets")))
        out.append(_Group(gid, items, length, skew, length_ref, skew_ref))
    return out


def _split(item: str, nets: frozenset[str]) -> tuple[str, ...]:
    if item in nets or "+" not in item:
        return (item,)
    parts = tuple(item.split("+"))
    return parts if all(p in nets for p in parts) else (item,)


def _single(model: CopperModel, label: str, net: str) -> _Len | str:
    pads = model.net_pads(net)
    if len({r.fp for r in pads}) < 2:
        return "single_pad"
    if len(pads) > MAX_PADS:
        return "many_pads"
    graph = model.net(net)
    if not graph.is_fully_routed():
        return "unrouted"
    path = pp.diameter(graph, pads)
    if path is None:
        return "unrouted"
    return _Len(label, path.length, (path.src.fp, path.dst.fp), (path.points[0].x, path.points[0].y))


def _leg(model: CopperModel, net: str, shared: int) -> tuple[int, PadRef, PadRef] | str:
    """Longest copper distance from the shared series part to a far pad of ``net``: (length, near, far)."""
    pads = model.net_pads(net)
    near = sorted(r for r in pads if r.fp == shared)
    far = [r for r in pads if r.fp != shared]
    if not near or not far or len(pads) > MAX_PADS:
        return "chain_ambiguous"
    graph = model.net(net)
    if not graph.is_fully_routed():
        return "unrouted"
    dist = graph.distances_from(near[0])
    reach = [
        (min(dist[n] for n in graph.nodes_of(r) if n in dist), r) for r in far if _reached(graph, dist, r)
    ]
    if not reach:
        return "unrouted"
    length, tip = max(reach, key=lambda t: (t[0], t[1]))
    return length, near[0], tip


def _reached(graph: Any, dist: Mapping[int, int], pad: PadRef) -> bool:
    return any(n in dist for n in graph.nodes_of(pad))


def _chain(model: CopperModel, label: str, parts: Sequence[str]) -> _Len | str:
    if len(parts) != 2:
        return "chain_unsupported"
    a, b = parts
    shared = sorted({r.fp for r in model.net_pads(a)} & {r.fp for r in model.net_pads(b)})
    if len(shared) != 1:
        return "chain_ambiguous"
    first, second = _leg(model, a, shared[0]), _leg(model, b, shared[0])
    if isinstance(first, str):
        return first
    if isinstance(second, str):
        return second
    path = model.net(a).shortest_path(first[2], first[1])
    at = (path.points[0].x, path.points[0].y) if path is not None else (0, 0)
    return _Len(label, first[0] + second[0], (first[2].fp, second[2].fp), at)


def _measure(model: CopperModel, static: BoardStatic, group: _Group, ctx: RuleContext | None) -> list[_Len]:
    names = frozenset(n.name for n in static.nets)
    out: list[_Len] = []
    for label in group.items:
        parts = _split(label, names)
        if not all(p in names for p in parts):
            if ctx:
                ctx.unknown(f"{RULE_ID}:net_missing", f"group {group.id}: {label} is not a net of the board")
            continue
        got = _single(model, label, parts[0]) if len(parts) == 1 else _chain(model, label, parts)
        if isinstance(got, str):
            if ctx:
                ctx.unknown(f"{RULE_ID}:{got}", f"group {group.id}: {label} is not measured ({got})")
            continue
        out.append(got)
    return out


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    record: bool,
) -> tuple[list[Violation], int, int]:
    groups = _groups(static, intent, ctx)
    if not groups:
        return [], 0, 0
    model = pp.copper_of(ctx, static, placement, routing)
    found: list[Violation] = []
    checked = 0
    for g in groups:
        lens = _measure(model, static, g, ctx if record else None)
        if g.max_length is not None:
            for ln in lens:
                checked += 1
                if ln.length > g.max_length:
                    found.append(
                        _viol(static, g, ln, ln.length, g.max_length, f"net:{ln.label}", (ln,), g.length_ref)
                    )
        if g.max_skew is not None and len(lens) >= 2:
            checked += 1
            hi = max(lens, key=lambda x: (x.length, x.label))
            lo = min(lens, key=lambda x: (x.length, x.label))
            if hi.length - lo.length > g.max_skew:
                found.append(
                    _viol(static, g, hi, hi.length - lo.length, g.max_skew, "skew", (hi, lo), g.skew_ref)
                )
    return found, checked, len(groups)


def _viol(
    static: BoardStatic,
    g: _Group,
    at: _Len,
    measured: int,
    limit: int,
    tag: str,
    lens: Sequence[_Len],
    ref: Limit,
) -> Violation:
    rows = sorted({r for ln in lens for r in ln.rows}, key=lambda r: static.footprints[r].key)
    fps = [static.footprints[r] for r in rows]
    skew = tag == "skew"
    return Violation(
        RULE_ID,
        tuple(f.key for f in fps),
        tuple(f.ref for f in fps),
        f"group:{g.id}|{tag}",
        measured,
        limit,
        "mm",
        at.at,
        magnitude=measured - limit,
        limit_ref=ref,
        side="both",
        nets=tuple(ln.label for ln in lens),
        extra={
            "group": g.id,
            "check": "skew" if skew else "length",
            "net": lens[-1].label if skew else at.label,
            "longest": lens[0].label,
            "shortest": lens[-1].label,
        },
    )


class TimingLen(RoutingOnly):
    id = RULE_ID
    tier: Tier = "HARD"
    version = 1
    default_priority: Priority | None = None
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
        found, _, groups = _evaluate(static, placement, routing, intent, ctx, True)
        if groups == 0:
            ctx.not_applicable("no matched group in the intent sets a length or skew limit")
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
        """Instances are the length checks (per item) and skew checks (per group) that were measured."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx, False)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        if e.get("check") == "skew":
            return (
                f"Group {e.get('group')}: routed skew is {nm_to_mm(v.measured):.3f} mm "
                f"(limit {nm_to_mm(v.limit or 0):.3f} mm); {e.get('longest')} is the longest, "
                f"{e.get('shortest')} the shortest. Add {nm_to_mm(v.measured - (v.limit or 0)):.3f} mm "
                f"of length to {e.get('shortest')}."
            )
        return (
            f"{e.get('net')} is {nm_to_mm(v.measured):.3f} mm of copper, over the "
            f"{nm_to_mm(v.limit or 0):.3f} mm "
            f"limit of group {e.get('group')}; shorten the route."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        excess = v.measured - (v.limit or 0)
        if e.get("check") == "skew":
            return [
                FixAction(
                    "reroute_hint",
                    {"net": str(e.get("shortest", "")), "change": "add_length", "length_nm": excess},
                )
            ]
        return [
            FixAction(
                "reroute_hint", {"net": str(e.get("net", "")), "change": "shorten", "length_nm": excess}
            )
        ]


REGISTRY.register(TimingLen())
