# ruff: noqa: E501
"""TIMING-DELAY: propagation delay and delay skew of matched groups, against limits the intent states.

Where TIMING-LEN counts copper length, this rule counts time. The delay of a net is the sum, over its copper
path, of each piece of track times the delay per millimetre of the layer it runs on (the effective
permittivity of the microstrip or stripline from the stack-up, with the solder mask on an outer layer),
plus the barrel delay of every via, plus an optional package delay the intent gives for the item
(``package_delay_ps`` of the group). Two nets of equal length on different layers, or with a different number
of vias, can differ by tens of picoseconds; a length rule cannot see that.

A matched group of the design intent may set ``max_delay_ps`` (every item) and ``max_delay_skew_ps`` (longest
minus shortest item). Limits come from the intent only: a group that states neither is not judged, a board
without such a group, or without a stack-up section, is not applicable. An item ``A+B`` is a chain through a
series part and adds both nets (an AC coupling capacitor of a converter lane, for example). A net that is not
fully routed or whose layers the stack-up does not describe is an unknown, not a finding.

Routing-stage and SOFT: the delay model is a closed-form estimate (accuracy 5 to 10 % of the delay, see the
impedance core), so a finding within that margin of its limit is an estimate, and the finding says which
layers had no reference plane beside them. Placement moves do not move copper: ``delta_cost`` is zero and
the rule holds its start value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.copper import CopperModel, CopperPath, PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin._delay import MASK_PARAMS, DelayModel, PathDelay, model_of
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "TIMING-DELAY"
SECTION: Final = "matched_groups"
MAX_PADS: Final = 16
FS_PER_PS: Final = 1000

PARAMS: Mapping[str, Param] = {
    "max_delay_ps": Param(
        0.0,
        "ps",
        "no default: 0 means the group states no maximum delay; a group's own max_delay_ps (or a limits "
        "entry on the group) sets it",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "max_delay_skew_ps": Param(
        -1.0,
        "ps",
        "no default: -1 means the group states no delay skew limit; a group's own max_delay_skew_ps (or a "
        "limits entry on the group) sets it; lane-to-lane windows are set by the converter and FPGA "
        "datasheets (implementation level)",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    **MASK_PARAMS,
}


@dataclass(frozen=True, slots=True)
class _Group:
    id: str
    items: tuple[str, ...]
    max_delay: int | None
    max_skew: int | None
    delay_ref: Limit
    skew_ref: Limit
    package: Mapping[str, int]
    """Package delay per item, fs."""


@dataclass(frozen=True, slots=True)
class _Delay:
    label: str
    total: int
    """fs, package delay included."""
    copper: PathDelay
    package: int
    rows: tuple[int, int]
    at: tuple[int, int]
    unreferenced: tuple[str, ...]

    @property
    def per_mm(self) -> float:
        return self.copper.total_fs / max(self.copper.track_length / 1e6, 1e-9)


def _groups(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[_Group]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    out: list[_Group] = []
    for n, entry in enumerate(approved(intent, SECTION)):
        gid = str(entry.get("id", f"group{n}"))
        keys = (group_key(f"{SECTION}/{gid}"),)
        d_ref = ctx.limit_for("max_delay_ps", PARAMS, keys)
        s_ref = ctx.limit_for("max_delay_skew_ps", PARAMS, keys)
        delay = round(float(d_ref.value) * FS_PER_PS) if float(d_ref.value) > 0 else None
        skew = round(float(s_ref.value) * FS_PER_PS) if float(s_ref.value) >= 0 else None
        if delay is None and skew is None:
            continue
        items = tuple(str(x) for x in as_list(entry.get("nets")))
        pkg = {
            str(k): round(float(v) * FS_PER_PS)
            for k, v in as_map(entry.get("package_delay_ps")).items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        out.append(_Group(gid, items, delay, skew, d_ref, s_ref, pkg))
    return out


def _split(item: str, nets: frozenset[str]) -> tuple[str, ...]:
    if item in nets or "+" not in item:
        return (item,)
    parts = tuple(item.split("+"))
    return parts if all(p in nets for p in parts) else (item,)


def _single_path(cm: CopperModel, net: str) -> tuple[CopperPath, int, int] | str:
    pads = cm.net_pads(net)
    if len({r.fp for r in pads}) < 2:
        return "single_pad"
    if len(pads) > MAX_PADS:
        return "many_pads"
    graph = cm.net(net)
    if not graph.is_fully_routed():
        return "unrouted"
    path = pp.diameter(graph, pads)
    if path is None:
        return "unrouted"
    return path, path.src.fp, path.dst.fp


def _leg(cm: CopperModel, net: str, shared: int) -> tuple[CopperPath, int] | str:
    """Longest copper path from the far end of ``net`` to the shared series part: (path, far row)."""
    pads = cm.net_pads(net)
    near = sorted(r for r in pads if r.fp == shared)
    far = [r for r in pads if r.fp != shared]
    if not near or not far or len(pads) > MAX_PADS:
        return "chain_ambiguous"
    graph = cm.net(net)
    if not graph.is_fully_routed():
        return "unrouted"
    dist = graph.distances_from(near[0])
    reach = [
        (min(dist[n] for n in graph.nodes_of(r) if n in dist), r) for r in far if _reached(graph, dist, r)
    ]
    if not reach:
        return "unrouted"
    tip: PadRef = max(reach, key=lambda t: (t[0], t[1]))[1]
    path = graph.shortest_path(tip, near[0])
    if path is None:
        return "unrouted"
    return path, tip.fp


def _reached(graph: Any, dist: Mapping[int, int], pad: PadRef) -> bool:
    return any(n in dist for n in graph.nodes_of(pad))


def _paths(cm: CopperModel, parts: Sequence[str]) -> tuple[list[CopperPath], tuple[int, int]] | str:
    if len(parts) == 1:
        got = _single_path(cm, parts[0])
        return got if isinstance(got, str) else ([got[0]], (got[1], got[2]))
    if len(parts) != 2:
        return "chain_unsupported"
    a, b = parts
    shared = sorted({r.fp for r in cm.net_pads(a)} & {r.fp for r in cm.net_pads(b)})
    if len(shared) != 1:
        return "chain_ambiguous"
    first, second = _leg(cm, a, shared[0]), _leg(cm, b, shared[0])
    if isinstance(first, str):
        return first
    if isinstance(second, str):
        return second
    return [first[0], second[0]], (first[1], second[1])


def _measure(
    cm: CopperModel,
    dm: DelayModel,
    static: BoardStatic,
    group: _Group,
    ctx: RuleContext | None,
) -> list[_Delay]:
    names = frozenset(n.name for n in static.nets)
    out: list[_Delay] = []
    for label in group.items:
        parts = _split(label, names)

        def skip(why: str, detail: str, label: str = label) -> None:
            if ctx:
                ctx.unknown(f"{RULE_ID}:{why}", f"group {group.id}: {label} is not measured ({detail})")

        if not all(p in names for p in parts):
            if ctx:
                ctx.unknown(f"{RULE_ID}:net_missing", f"group {group.id}: {label} is not a net of the board")
            continue
        got = _paths(cm, parts)
        if isinstance(got, str):
            skip(got, got)
            continue
        paths, rows = got
        delays = [dm.path(p) for p in paths]
        if any(d is None for d in delays):
            skip("stackup_gap", "the stack-up does not describe a layer or gap the route uses")
            continue
        ds = [d for d in delays if d is not None]
        copper = PathDelay(
            sum(d.total_fs for d in ds),
            sum(d.track_fs for d in ds),
            sum(d.via_fs for d in ds),
            sum(d.track_length for d in ds),
            sum(d.via_count for d in ds),
            tuple(sorted({u for d in ds for u in d.unreferenced})),
        )
        pkg = group.package.get(label, 0)
        p0 = paths[0].points[0]
        out.append(_Delay(label, copper.total_fs + pkg, copper, pkg, rows, (p0.x, p0.y), copper.unreferenced))
    return out


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    record: bool,
) -> tuple[list[Violation], int, int] | str:
    groups = _groups(static, intent, ctx)
    if not groups:
        return "no matched group in the intent sets a delay or delay skew limit"
    if not static.stackup.from_file:
        return "the board file has no stack-up section, so there is no per-layer permittivity"
    plane = rc.plane_nets(ctx, static)
    cm = model_of(ctx, plane, static, placement, routing)
    dm = DelayModel.build(ctx, cm, plane, static.stackup)
    if dm is None:
        return "the board file has no stack-up section, so there is no per-layer permittivity"
    found: list[Violation] = []
    checked = 0
    for g in groups:
        ds = _measure(cm, dm, static, g, ctx if record else None)
        if g.max_delay is not None:
            for d in ds:
                checked += 1
                if d.total > g.max_delay:
                    found.append(
                        _viol(static, g, d, d.total, g.max_delay, f"net:{d.label}", (d,), g.delay_ref)
                    )
        if g.max_skew is not None and len(ds) >= 2:
            checked += 1
            hi = max(ds, key=lambda x: (x.total, x.label))
            lo = min(ds, key=lambda x: (x.total, x.label))
            if hi.total - lo.total > g.max_skew:
                found.append(
                    _viol(static, g, hi, hi.total - lo.total, g.max_skew, "skew", (hi, lo), g.skew_ref)
                )
    if record:
        for layer in sorted(dm.missing):
            ctx.unknown(f"{RULE_ID}:stackup_layer", f"{layer}: stack-up lacks thickness or permittivity")
        noted = sorted({u for g in groups for d in _measure(cm, dm, static, g, None) for u in d.unreferenced})
        for layer in noted:
            ctx.unknown(
                f"{RULE_ID}:no_reference",
                f"{layer}: no reference plane beside it; delay taken from the neighbouring dielectric",
            )
    return found, checked, len(groups)


def _viol(
    static: BoardStatic,
    g: _Group,
    at: _Delay,
    measured: int,
    limit: int,
    tag: str,
    ds: Sequence[_Delay],
    ref: Limit,
) -> Violation:
    rows = sorted({r for d in ds for r in d.rows}, key=lambda r: static.footprints[r].key)
    fps = [static.footprints[r] for r in rows]
    skew = tag == "skew"
    longest, shortest = ds[0], ds[-1]
    return Violation(
        RULE_ID,
        tuple(f.key for f in fps),
        tuple(f.ref for f in fps),
        f"group:{g.id}|{tag}",
        measured,
        limit,
        "ps",
        at.at,
        cost=1.0 + (measured - limit) / max(limit, 1),
        limit_ref=ref,
        side="both",
        nets=tuple(d.label for d in ds),
        extra={
            "group": g.id,
            "check": "skew" if skew else "delay",
            "net": shortest.label if skew else at.label,
            "longest": longest.label,
            "shortest": shortest.label,
            "longest_ps": longest.total / FS_PER_PS,
            "shortest_ps": shortest.total / FS_PER_PS,
            "vias_longest": longest.copper.via_count,
            "vias_shortest": shortest.copper.via_count,
            "via_ps_longest": longest.copper.via_fs / FS_PER_PS,
            "via_ps_shortest": shortest.copper.via_fs / FS_PER_PS,
            "package_ps": (longest.package - shortest.package) / FS_PER_PS
            if skew
            else at.package / FS_PER_PS,
            "fs_per_mm_shortest": round(shortest.per_mm),
            "unreferenced_layers": ",".join(sorted({u for d in ds for u in d.unreferenced})),
        },
    )


class TimingDelay(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks", "vias", "zones"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        got = _evaluate(static, placement, routing, intent, ctx, True)
        if isinstance(got, str):
            ctx.not_applicable(got)
            return []
        return got[0]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the delay checks (per item) and skew checks (per group) that were measured."""
        got = _evaluate(static, placement, routing, intent, ctx, False)
        if isinstance(got, str):
            return 0, 0
        return got[1], len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        limit = (v.limit or 0) / FS_PER_PS
        measured = v.measured / FS_PER_PS
        est = (
            " (closed-form estimate; layers without a reference plane: " + str(e["unreferenced_layers"]) + ")"
            if e.get("unreferenced_layers")
            else " (closed-form estimate)"
        )
        if e.get("check") == "skew":
            return (
                f"Group {e.get('group')}: routed delay skew is {measured:.1f} ps (limit {limit:.1f} ps)"
                f"{est}; {e.get('longest')} is the slowest ({e.get('longest_ps')} ps, {e.get('vias_longest')} vias), "
                f"{e.get('shortest')} the fastest ({e.get('shortest_ps')} ps, {e.get('vias_shortest')} vias). "
                f"Add about {_length_mm(v):.3f} mm of copper to {e.get('shortest')}, or remove delay from "
                f"{e.get('longest')}."
            )
        return (
            f"{e.get('net')} has {measured:.1f} ps of delay, over the {limit:.1f} ps limit of group "
            f"{e.get('group')}{est}; shorten the route."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        excess = v.measured - (v.limit or 0)
        if e.get("check") == "skew":
            return [
                FixAction(
                    "reroute_hint",
                    {
                        "net": str(e.get("shortest", "")),
                        "change": "add_length",
                        "length_nm": mm_to_nm(_length_mm(v)),
                        "delay_fs": excess,
                    },
                )
            ]
        return [
            FixAction("reroute_hint", {"net": str(e.get("net", "")), "change": "shorten", "delay_fs": excess})
        ]


def _length_mm(v: Violation) -> float:
    """Copper length that removes the excess skew on the fastest net's own delay per millimetre."""
    rate = float(v.extra.get("fs_per_mm_shortest") or 0)
    excess = v.measured - (v.limit or 0)
    return nm_to_mm(round(excess / rate * 1e6)) if rate > 0 else 0.0


REGISTRY.register(TimingDelay())
