"""The router: board model in; tracks, vias, pour zones and a reason per open connection out.

Pure (no KiCad, network or file writing), integer nm in the board-local frame, deterministic: the same
inputs give the same items with the same ids. Existing copper is never changed. Pour zones are planned,
not filled: a poured net is verified only after a refill.

Partition zones (``RouteOptions.zones`` or the intent's ``zone_mode``; off by default) keep foreign nets out
of the analog / digital partitions and the converter bodies the lint judges (``zones.build_zones``, with the
lint engine's rules, weights and overrides). Off, or with no zone to build, the kernel calls and the result
are as before. With a zone built, the yield order (``RouteOptions.yield_by_speed`` or the intent's
``yield_by_speed``, default ``analog_first``) gives every net a factor: the kernel calls carry the factors
(``NET_YIELD``), and a walled net that keeps an open connection is routed once more without its zones. The
commit order stays the plan's; with the intent's ``yield_commit_order: quiet_first`` the nets that never give
way are routed and committed first inside their plan tier.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

import numpy as np

from copperlint.copper import CopperModel, Ring
from copperlint.copper.kernels import idist
from copperlint.copper.values import PadRef
from copperlint.core.model import BoardStatic, Placement, Polygon, Routing, Track, Via, Zone
from copperlint.intent.zone_params import intent_zone_params
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin.via_in_pad import PARAMS as VIA_IN_PAD_PARAMS
from copperlint.rules.builtin.via_in_pad import allowed_via_in_pad, exposed_pads
from copperlint.rules.engine import active_rules
from copperlint.rules.params import build_override_index, part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY, UNLABELLED_VERSION, RuleSet, load_catalog
from copperlint.solver.pour import (
    DEFAULT_SPLIT_GAP_NM,
    POUR_PREFIX,
    PourSettings,
    PourZone,
    SplitArea,
    plan_planes,
    plan_pour,
)
from copperlint.solver.route import maze
from copperlint.solver.route.budget import SHARES
from copperlint.solver.route.commit import NetWork, Session, Unrouted
from copperlint.solver.route.fanout import MAX_NM, FanoutMiss, FanoutNet, FanoutResult, fanout
from copperlint.solver.route.grid import Grid, make_grid, pitch_for
from copperlint.solver.route.key import Key
from copperlint.solver.route.lns import END_NAMES
from copperlint.solver.route.obstacles import BLOCKED, RuleClass, rasterise, stencils
from copperlint.solver.route.plan import POUR, PlanNet, RouteOptions, RoutingPlan, make_plan
from copperlint.solver.route.planes import PlaneMap, PlaneRow
from copperlint.solver.route.refs import build_refs
from copperlint.solver.route.tree import Group, pin_of, prim_order
from copperlint.solver.route.zones import (
    YIELD_KEEPS,
    YIELD_STALL,
    ZonePlan,
    build_zones,
    quiet_first,
    yield_permille,
)
from copperlint.solver.wire import Obstacles, WireRules

KERNEL_VERSION: Final = 0
"""The Python reference."""
MIN_SPOKE_NM: Final = 250_000
"""Heuristic: smallest thermal spoke width of a router pour."""
MIN_THERMAL_GAP_NM: Final = 200_000
BOARD_ZONE: Final = "board_zone"

__all__ = ["NetResult", "PlaneRow", "RouteOptions", "RouteResult", "Unrouted", "route_board"]


@dataclass(frozen=True, slots=True)
class NetResult:
    name: str
    method: str
    status: str
    """``routed``, ``partial``, ``unrouted`` or ``poured_unverified``."""
    connections: int
    routed_connections: int
    segments: int
    length_nm: int
    vias: int
    layers: tuple[str, ...]
    width_nm: int
    unrouted: tuple[Unrouted, ...]
    fanout_vias: int = 0
    """Of ``vias``: the dog-bone vias of a plane net."""


@dataclass(frozen=True, slots=True)
class RouteResult:
    nets: tuple[NetResult, ...]
    """Sorted by name."""
    tracks: tuple[Track, ...]
    vias: tuple[Via, ...]
    zones: tuple[PourZone, ...]
    pitch_nm: int
    classes: tuple[RuleClass, ...]
    costs: Mapping[str, int]
    iterations_run: int
    expansions_used: int
    overused_final: int
    exact_rejects: int
    retries: int
    notes: tuple[str, ...]
    planes: tuple[PlaneRow, ...] = ()
    """The plane rows that carry a routed net, in stack order."""
    fanout_ids: frozenset[str] = frozenset()
    """Uuids of the fanout vias and their stubs (also in ``vias`` and ``tracks``)."""
    fanout_misses: tuple[FanoutMiss, ...] = ()
    fanout_pads: Mapping[tuple[str, str], str] = field(default_factory=lambda: {})
    """``(REF.number, part key)`` -> uuid of the via, for the pads that got a fanout via."""
    units: Mapping[str, int] = field(default_factory=lambda: dict.fromkeys(SHARES, 0))
    """Work units (expansions) spent per stage: negotiate, legal, ripup, retry, joins. Their sum is
    ``expansions_used`` once the caller has added its ``joins``."""
    key: Key = Key(open=0)
    """The routing key (open connections, HARD, soft, shape, tie-break): the kernel's key of its first full
    call (with large-neighbourhood search: of the round kept), with ``open`` counted on the committed copper.
    The other fields do not follow the single-net retries after the exact check."""
    lns: Mapping[str, int | str] | None = None
    """Large-neighbourhood search counters (steps, accepts, lateral, refused, end); None if off."""
    partition_zones: ZonePlan | None = None
    """The zones the kernel calls carried; None when zones are off or none was built."""
    zone_relaxed: int = 0
    """Committed connections that enter a cell walled for their net (routed by the relaxed retry)."""
    relaxed: tuple[tuple[str, str, str], ...] = ()
    """Those connections as ``(net, zone id, cause)`` (the first zone each enters; ``walled_out``, ``yield``
    or ``unzoned``), in commit order."""


def _allow_in_pads(
    static: BoardStatic, intent: Mapping[str, Any], fab: Mapping[str, Any], pour_nets: frozenset[str]
) -> frozenset[PadRef]:
    """Pads a via may sit in: those of a part whose approved VIA-IN-PAD policy is ``allowed``, exposed pads
    on a pour net where VIA-IN-PAD exempts thermal pads, and pads a person allowed or required."""
    ctx = with_overrides(RuleContext("VIA-IN-PAD", 1.0, fab), static, intent, VIA_IN_PAD_PARAMS)
    out: set[PadRef] = set()
    by_person = allowed_via_in_pad(static, intent, fab)
    for row, fp in enumerate(static.footprints):
        out |= {PadRef(row, j) for j, pad in enumerate(fp.pads) if pad.number and pin_key(fp, j) in by_person}
        key = (part_key(fp),)
        if ctx.limit_for("policy", VIA_IN_PAD_PARAMS, key).value == "allowed":
            out |= {PadRef(row, j) for j in range(len(fp.pads))}
        elif ctx.limit_for("exempt_thermal_pads", VIA_IN_PAD_PARAMS, key).value:
            factor = float(ctx.param("ep_area_factor", VIA_IN_PAD_PARAMS))
            out |= {PadRef(row, j) for j in exposed_pads(fp, factor) if fp.pads[j].net in pour_nets}
    return frozenset(out)


def _plane_net(plan: RoutingPlan, net: PlanNet) -> PlaneRow | None:
    """The plane row ``net`` rides, when the plan pours it there."""
    row = plan.planes.row_for_net(net.name)
    if row is not None and net.method == POUR and net.pour_layers == (row.layer,):
        return row
    return None


def _live_rows(plan: RoutingPlan) -> tuple[PlaneRow, ...]:
    """Plane rows whose own net the plan pours on that plane, in stack order."""
    own = {n.name for n in plan.nets if _plane_net(plan, n) is not None}
    return tuple(r for r in plan.planes.rows if r.net in own)


def _zones(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    rules: WireRules,
    plan: RoutingPlan,
    notes: list[str],
) -> tuple[list[PourZone], list[SplitArea]]:
    out: list[PourZone] = []
    areas: list[SplitArea] = []
    on_plane = {n.name for n in plan.nets if _plane_net(plan, n) is not None}
    rows = tuple(r for r in _live_rows(plan) if r.source != BOARD_ZONE)  # a board zone is the plane already
    if rows:
        nets = [n for n in plan.nets if n.name in on_plane]
        clearance = max(n.clearance for n in nets)
        settings = PourSettings(
            nets=(),
            layers=(),
            policy="auto",
            clearance=clearance,
            thermal_gap=max(clearance, MIN_THERMAL_GAP_NM),
            thermal_bridge=max(max(n.width for n in nets), rules.min_width, MIN_SPOKE_NM),
            net_clearance={n.name: n.clearance for n in nets},
        )
        made = plan_planes(static, placement, routing, intent, PlaneMap(rows), settings)
        out += made.zones
        areas += made.areas
        notes += made.notes
    for net in sorted(
        (n for n in plan.nets if n.method == POUR and n.name not in on_plane), key=lambda n: n.name
    ):
        settings = PourSettings(
            nets=(net.name,),
            layers=net.pour_layers,
            policy="solid",
            clearance=net.clearance,
            thermal_gap=max(net.clearance, MIN_THERMAL_GAP_NM),
            thermal_bridge=max(net.width, rules.min_width, MIN_SPOKE_NM),
        )
        made = plan_pour(static, placement, routing, intent, settings)
        out += made.zones
        notes += made.notes
    return out, areas


def _ring(pts: Sequence[tuple[int, int]]) -> Ring:
    return Ring(Polygon(np.array(pts, dtype=np.int64)))


def _fanout_nets(
    model: CopperModel,
    plan: RoutingPlan,
    zones: Sequence[PourZone],
    areas: Sequence[SplitArea],
    user: Sequence[Zone] = (),
) -> list[FanoutNet]:
    """One entry per plane net: its plane layer, and the regions its vias must stay in or out of."""
    out: list[FanoutNet] = []
    for n in sorted(plan.nets, key=lambda n: n.name):
        row = _plane_net(plan, n)
        if row is None or row.layer not in model.layer_index:
            continue
        here = sorted((z for z in zones if z.layer == row.layer), key=lambda z: z.name)
        cut = tuple(_ring(a.outline) for a in sorted(areas, key=lambda a: a.name) if row.layer in a.layers)
        own_zone: Zone | None = None
        if row.source == BOARD_ZONE:
            mine = [z for z in user if z.net == n.name and not z.teardrop and row.layer in z.layers]
            if len(mine) == 1:  # one zone of its own on the layer: the via stays inside its copper
                own_zone = mine[0]
            # the user's zones of other nets on the plane layer: a via there would lose its copper to them
            cut += tuple(
                _ring(tuple((int(x), int(y)) for x, y in z.outline.pts.tolist()))
                for z in user
                if z.net is not None and z.net != n.name and not z.teardrop and row.layer in z.layers
            )
        elif not any(z.net == n.name for z in here):
            continue  # no zone of its own on the plane: its pads are held, not fanned out
        if n.name == row.net:
            others = tuple(_ring(z.outline) for z in here if z.net != row.net)
            region = (
                _ring(tuple((int(x), int(y)) for x, y in own_zone.outline.pts.tolist())) if own_zone else None
            )
            out.append(
                FanoutNet(
                    n.name,
                    model.layer_index[row.layer],
                    n.width,
                    n.via,
                    n.drill,
                    region=region,
                    region_id=own_zone.name if own_zone else "",
                    exclude=others + cut,
                )
            )
            continue
        zone = next((z for z in here if z.net == n.name), None)
        if zone is None:
            continue
        pid = (
            zone.name.removeprefix(f"{POUR_PREFIX}{n.name}:{row.layer}:") if zone.name.count(":") > 3 else ""
        )
        out.append(
            FanoutNet(
                n.name,
                model.layer_index[row.layer],
                n.width,
                n.via,
                n.drill,
                region=_ring(zone.outline),
                region_id=pid,
                region_inset=DEFAULT_SPLIT_GAP_NM // 2,
                exclude=cut,
            )
        )
    return out


def _zoneless(plan: RoutingPlan, zones: Sequence[PourZone]) -> dict[str, PlaneRow]:
    """Plane nets whose plane got no zone of their own (``plan_planes`` dropped them): they are not poured."""
    out: dict[str, PlaneRow] = {}
    for n in plan.nets:
        row = _plane_net(plan, n)
        if row is not None and row.source != BOARD_ZONE:
            if not any(z.net == n.name and z.layer == row.layer for z in zones):
                out[n.name] = row
    return out


def _without_plane_fill(routing: Routing, layers: frozenset[str]) -> Routing:
    """``routing`` with the fill of every zone on a plane layer dropped: the router refills those planes."""
    if not any(z.filled and layers.intersection(z.layers) for z in routing.zones):
        return routing
    zones = tuple(
        replace(z, filled=()) if z.filled and layers.intersection(z.layers) else z for z in routing.zones
    )
    return Routing(routing.tracks, routing.arcs, routing.vias, zones)


def _groups(
    static: BoardStatic,
    obs: Obstacles,
    net: PlanNet,
    pour_layers: frozenset[int],
    fanned: Collection[PadRef] = (),
    held: Collection[PadRef] = (),
) -> tuple[list[Group], int]:
    """The terminal groups to connect, in order, and the number of pads of the net.

    A pad with a fanout via is joined to its plane already; a ``held`` pad (a region net's fanout miss)
    gets no kernel drop, which could land in another net's region."""
    groups: list[Group] = []
    pads = 0
    for refs in obs.model.net(net.name).pad_components():
        pads += len(refs)
        if net.method == POUR:
            if any(r in fanned for r in refs):
                continue
            refs = [r for r in refs if r not in held]
        pins = sorted((pin_of(static, obs, r) for r in refs), key=lambda p: p.key)
        if not pins:
            continue
        if net.method == POUR and any(pour_layers.intersection(obs.model.pad(r).layers) for r in refs):
            continue
        groups.append(Group(tuple(pins)))
    return prim_order(groups), pads


def _zone_plan(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    options: RouteOptions,
    plan: RoutingPlan,
    model: CopperModel,
    grid: Grid,
    layers: Sequence[int],
    ruleset: RuleSet | None,
    notes: list[str],
) -> ZonePlan | None:
    """The partition zones of the plan's nets, or None (zones off, or no zone relates a net; with approved
    partitions the route notes then say why). The mode is
    ``options.zones``, else the intent's; the rules are read as the lint engine reads them (``ruleset``,
    default the built-in rules). Zones lie on the track layers only (``layers`` are the grid's model layer
    indices); pour-method nets get no wall and no price."""
    zp, errors = intent_zone_params(intent, include_proposed=options.include_proposed)
    notes.extend(f"zones: {e}" for e in errors)
    if options.zones is not None:
        zp = replace(zp, mode=options.zones)
    if options.yield_by_speed is not None:
        zp = replace(zp, yield_by_speed=options.yield_by_speed)
    if zp.mode == "off":
        return None
    if ruleset is None:  # the built-in rules are registered: this module imports rules.builtin
        ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), UNLABELLED_VERSION)
    rs = ruleset
    active = {a.rule.id: a for a in active_rules(rs, intent, routing)}
    overrides = build_override_index(static, intent, rs.rules)
    track = tuple(li for li, b in enumerate(layers) if model.layers[b] in plan.layers)
    built = build_zones(
        static,
        placement,
        intent,
        grid=grid,
        layers=track,
        nets=[n.name for n in plan.nets],
        facts=facts,
        fab=fab,
        params=zp,
        active=active,
        overrides=overrides,
        terms_off=plan.terms_off,
    )
    if built is None or not built.zones:
        # nothing to keep apart: the result stays as with zones off, with a word why when there are partitions
        if built is not None and built.partitions:
            why = "; ".join(built.notes) or "no net is foreign to a partition or crosses one"
            notes.append(f"zones ({built.mode}): none built for {built.partitions} partition(s): {why}")
        return None
    return built.without((n.name for n in plan.nets if n.method == POUR), "poured")


def _with_reference(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    options: RouteOptions,
    plan: RoutingPlan,
    model: CopperModel,
    grid: Grid,
    layers: Sequence[int],
    ruleset: RuleSet | None,
    zone_plan: ZonePlan,
    pours: Sequence[PourZone],
    fan: FanoutResult | None,
    notes: list[str],
) -> ZonePlan:
    """``zone_plan`` with the reference-plane prices of its nets (``refs.build_refs``), unless
    ``detour_reference`` is ``off`` (``options``, else the intent's) or no net is judged."""
    zp, _errors = intent_zone_params(intent, include_proposed=options.include_proposed)  # noted by _zone_plan
    switch = options.detour_reference or zp.detour_reference
    if switch == "off":
        return zone_plan
    if ruleset is None:
        ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), UNLABELLED_VERSION)
    active = {a.rule.id: a for a in active_rules(ruleset, intent, routing)}
    overrides = build_override_index(static, intent, ruleset.rules)
    track = tuple(li for li, b in enumerate(layers) if model.layers[b] in plan.layers)
    returns = tuple(
        (v.net, (int(v.at[0]), int(v.at[1])), model.via_span(v)) for v in (fan.vias if fan else ()) if v.net
    )
    built = build_refs(
        static,
        placement,
        routing,
        intent,
        model=model,
        grid=grid,
        layers=layers,
        track=track,
        nets=[n.name for n in plan.nets],
        facts=facts,
        via_cost=plan.via_cost or maze.VIA_COST,
        fab=fab,
        active=active,
        overrides=overrides,
        pours=pours,
        returns=returns,
        skip=frozenset(n.name for n in plan.nets if n.method == POUR),
        via_radius=max((n.via for n in plan.nets), default=0) // 2,
        terms_off=plan.terms_off,
    )
    if built is None:
        return zone_plan
    notes.extend(f"detour reference: {t}" for t in built.notes)
    return replace(zone_plan, reference=built)


@dataclass(slots=True)
class _Prepared:
    plan: RoutingPlan
    model: CopperModel
    grid: Grid
    classes: list[RuleClass]
    zones: list[PourZone]
    pads: dict[str, int]
    works: list[NetWork]
    costs: dict[str, int]
    iterations: int
    session: Session | None
    """None when no net is in scope."""
    notes: list[str]
    fan: FanoutResult | None = None
    late: Mapping[str, tuple[Unrouted, ...]] = field(default_factory=lambda: {})
    """Connections no fanout reaches and no kernel drop may try (a region net's pad)."""


def _prepare(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    rules: WireRules,
    options: RouteOptions,
    ruleset: RuleSet | None = None,
) -> _Prepared:
    model = CopperModel(static, placement, routing)
    obs = Obstacles(static, placement, routing, model, rules)
    plan = make_plan(static, placement, routing, intent, fab, facts, rules, model, options)
    notes = list(plan.notes)
    live = frozenset(r.layer for r in _live_rows(plan))
    if live:
        # the planes a net rides are refilled in the copy, so the fill the file holds is not an obstacle
        bare = _without_plane_fill(routing, live)
        if bare is not routing:
            routing = bare
            model = CopperModel(static, placement, routing)
            obs = Obstacles(static, placement, routing, model, rules)
    if model.unfilled_zones:
        notes.append(
            f"{len(model.unfilled_zones)} zone(s) are not filled in the file; their later fill is not checked"
        )
    zones, areas = _zones(static, placement, routing, intent, rules, plan, notes)

    keys = {n.name: RuleClass(n.width, n.clearance, n.via, n.drill) for n in plan.nets}
    classes = sorted(set(keys.values()), key=lambda c: (c.width, c.clearance, c.via, c.drill))
    smallest = (
        min((c.width for c in classes), default=rules.default.width),
        min((c.clearance for c in classes), default=rules.default.clearance),
    )
    pitch = plan.pitch or pitch_for(*smallest, rules.margin)
    outline = [(int(x), int(y)) for x, y in placement.outline.outer.pts.tolist()]
    grid = make_grid(outline, pitch)
    if grid.p > max(pitch, 50_000):
        notes.append("grid pitch raised to stay under the cell cap")

    used = set(plan.layers) | {name for n in plan.nets for name in n.pour_layers}
    layers = tuple(i for i, name in enumerate(model.layers) if name in used)
    zone_notes: list[str] = []
    zone_plan: ZonePlan | None = None
    if plan.nets:
        zone_plan = _zone_plan(
            static,
            placement,
            routing,
            intent,
            fab,
            facts,
            options,
            plan,
            model,
            grid,
            layers,
            ruleset,
            zone_notes,
        )
    if zone_plan is not None and zone_plan.yields and zone_plan.commit_order == "quiet_first":
        # asked for: inside a plan tier the nets that never give way go first, the rest keep their plan order
        # (routing order, kernel order, commit order)
        factor = dict(zip((nz.net for nz in zone_plan.nets), zone_plan.yields, strict=True))
        at = quiet_first([n.tier for n in plan.nets], [factor[n.name] for n in plan.nets])
        ordered = [plan.nets[i] for i in at]
        plan = replace(plan, nets=tuple(ordered))
        zone_plan = zone_plan.reordered([n.name for n in ordered])
    owners = {n.name: i + 1 for i, n in enumerate(plan.nets)}
    pour_nets = frozenset(n.name for n in plan.nets if n.method == POUR)
    allow = _allow_in_pads(static, intent, fab, pour_nets)

    fan: FanoutResult | None = None
    late: dict[str, list[Unrouted]] = {}
    held: set[PadRef] = set()
    for name, row in sorted(_zoneless(plan, zones).items()):
        notes.append(f"net {name}: no zone on plane {row.layer}, so its pads are left open")
        for k, r in enumerate(model.net_pads(name)):
            fp = static.footprints[r.fp]
            held.add(r)
            if k == 0:
                continue  # n pads are n - 1 connections: the first pad is the one the rest are joined to
            late.setdefault(name, []).append(
                Unrouted(name, "", f"{fp.ref}.{fp.pads[r.pad].number}", f"no zone on plane {row.layer}")
            )
    fan_nets = _fanout_nets(model, plan, zones, areas, routing.zones) if pour_nets else []
    if fan_nets:
        limit = plan.fanout_max or MAX_NM
        fan = fanout(static, placement, obs, fan_nets, via_in_pad=allow, max_nm=limit, origin=static.origin)
        region = {n.name for n in fan_nets if n.region is not None}
        for miss in fan.misses:
            if miss.net in region:
                held.add(miss.pad)
                fp = static.footprints[miss.pad.fp]
                name = f"{fp.ref}.{fp.pads[miss.pad.pad].number}"
                late.setdefault(miss.net, []).append(Unrouted(miss.net, "", name, miss.reason))
        if fan.misses:
            notes.append(
                f"fanout: {len(fan.misses)} plane pad(s) have no via position, so they keep the drop"
            )

    if zone_plan is not None:
        zone_plan = _with_reference(
            static,
            placement,
            routing,
            intent,
            fab,
            facts,
            options,
            plan,
            model,
            grid,
            layers,
            ruleset,
            zone_plan,
            zones,
            fan,
            zone_notes,
        )

    works: list[NetWork] = []
    pads: dict[str, int] = {}
    for i, n in enumerate(plan.nets):
        # Only the last pour layer (the plane) joins a pad by itself. A pour on another layer is cut up by
        # tracks, so its pads also drop to the plane.
        on = frozenset(model.layer_index[name] for name in n.pour_layers[-1:])
        groups, pads[n.name] = _groups(static, obs, n, on, fan.pads if fan else (), held)
        mask = sum(1 << li for li, b in enumerate(layers) if b in on)
        k = classes.index(keys[n.name])
        works.append(NetWork(n, k, i + 1, groups, mask, frozenset(model.net_pads(n.name))))

    costs = {
        "orth": maze.ORTH,
        "diag": maze.DIAG,
        "bend45": maze.BEND45,
        "bend90": maze.BEND90,
        "via": plan.via_cost or maze.VIA_COST,
        "pres0": maze.PRES0,
        "pres_growth": maze.PRES_GROWTH,
        "hist": maze.HIST,
    }
    iterations = plan.iterations or maze.ITERATIONS
    session: Session | None = None
    if works:
        raster = rasterise(obs, grid, classes, layers, owners, allow)
        for li, b in enumerate(layers):
            if model.layers[b] not in plan.layers:  # a pour-only layer takes no track
                raster.blk[:, li] = BLOCKED
        off, idx = stencils(grid, classes, rules.margin, rules.hole_to_hole)
        poured = {name for n in plan.nets for name in n.pour_layers}
        mult = [maze.POUR_LAYER_MULT if model.layers[b] in poured else 1000 for b in layers]
        params = [
            *costs.values(),
            iterations,
            maze.EXP_SEARCH,
            plan.budget,
            0,
            maze.HIST_CAP,
            maze.PRES_CAP,
            maze.DROP_LIMIT_NM * maze.ORTH // grid.p,
            maze.pack_window(-(-maze.WINDOW_NM // grid.p), maze.RIPUP_ROUNDS),
        ]
        shares = {**SHARES, **options.shares}
        notes.extend(zone_notes)
        session = Session(
            static,
            placement,
            obs,
            grid,
            raster,
            works,
            mult,
            off,
            idx,
            params,
            allow,
            shares=shares,
            lns=options.lns,
            seed=options.seed,
            zones=zone_plan,
        )
    return _Prepared(
        plan,
        model,
        grid,
        classes,
        zones,
        pads,
        works,
        costs,
        iterations,
        session,
        notes,
        fan,
        {k: tuple(v) for k, v in late.items()},
    )


def count_unrouted(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    rules: WireRules,
    options: RouteOptions,
) -> tuple[int, int, int]:
    """``(open connections, all connections, expansions)`` of the negotiation alone: nothing is exact
    checked or committed, so it is an estimate for comparing placements, not a routing result. It runs the
    one-pool kernel, which takes no zones."""
    pre = _prepare(static, placement, routing, intent, fab, facts, rules, replace(options, zones="off"))
    total = sum(max(pre.pads[w.plan.name] - 1, 0) for w in pre.works)
    if pre.session is None:
        return 0, total, 0
    open_ = 0
    for pins, conns in pre.session.run(range(len(pre.works)), 0, staged=False):
        open_ += len(pins.missing) + sum(c.status != maze.ROUTED for c in conns)
    open_ += sum(len(v) for v in pre.late.values())
    return open_, total, pre.session.expansions


def route_board(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    rules: WireRules,
    options: RouteOptions | None = None,
    ruleset: RuleSet | None = None,
) -> RouteResult:
    """Route the board (see the module docstring). ``rules`` as ``copperlint wire`` builds them; ``ruleset``
    is the lint's rule set the zones are read with (default: the built-in rules)."""
    pre = _prepare(static, placement, routing, intent, fab, facts, rules, options or RouteOptions(), ruleset)
    plan, model, grid, classes, zones = pre.plan, pre.model, pre.grid, pre.classes, pre.zones
    pads, works, costs, iterations = pre.pads, pre.works, pre.costs, pre.iterations
    session, notes = pre.session, pre.notes
    fan = pre.fan
    tracks: list[Track] = list(fan.tracks) if fan else []
    vias: list[Via] = list(fan.vias) if fan else []
    fan_vias = Counter(v.net for v in fan.vias) if fan else Counter[str | None]()
    fan_segments = Counter(t.net for t in fan.tracks) if fan else Counter[str | None]()
    results: list[NetResult] = []
    if session is not None:
        for work, done in zip(works, session.commit_all(), strict=True):
            made = session.tracks_of(work, done, static.origin)
            holes = session.vias_of(work, done, static.origin)
            tracks += made
            vias += holes
            n = work.plan
            total = pads[n.name] - 1
            late = pre.late.get(n.name, ())
            done.unrouted.extend(late)
            routed = max(total - len(done.unrouted), 0)
            if done.unrouted:
                status = "partial" if routed else "unrouted"
            else:
                status = "poured_unverified" if n.method == POUR else "routed"
            results.append(
                NetResult(
                    n.name,
                    n.method,
                    status,
                    total,
                    routed,
                    len(made) + fan_segments[n.name],
                    sum(idist(t.start, t.end) for t in made),
                    len(holes) + fan_vias[n.name],
                    _used_layers(model.layers, made, n.pour_layers),
                    n.width,
                    tuple(sorted(done.unrouted, key=lambda u: (u.to_pin, u.from_pin, u.reason))),
                    fan_vias[n.name],
                )
            )
    zone_plan = session.zones if session is not None else None
    zone_costs = {"zone_mult": zone_plan.zone_mult} if zone_plan is not None else {}
    if zone_plan is not None and zone_plan.yields:
        # the factor table of the order used (by rank) and the stall count of the stop rule
        order = zone_plan.yield_by_speed
        for rank, name in enumerate(("quiet", "slow", "medium", "fast")):
            zone_costs[f"yield_{name}_permille"] = yield_permille(order, rank)
        zone_costs["yield_stall"] = YIELD_STALL
        # a net that never gives way can still be routed through its walls when it has no way round at all
        # (the relaxed retry, the reroute without zones): say so
        names = [nz.net for nz in zone_plan.nets]
        factor = dict(zip(names, zone_plan.yields, strict=True))
        rank = dict(zip(names, zone_plan.ranks, strict=True))
        for net, zone, cause in session.relaxed if session is not None else ():
            if factor.get(net, YIELD_KEEPS) < YIELD_KEEPS:
                notes.append(
                    f"zones: {net} never gives way (yield rank {rank[net]}) but had no way round: routed "
                    f"through its wall in {zone} (cause {cause})"
                )
    return RouteResult(
        tuple(sorted(results, key=lambda r: r.name)),
        tuple(tracks),
        tuple(vias),
        tuple(zones),
        grid.p,
        tuple(classes),
        {**costs, **zone_costs, "iterations": iterations, "budget": plan.budget},
        session.iterations_run if session else 0,
        session.expansions if session else 0,
        session.overused if session else 0,
        session.exact_rejects if session else 0,
        session.retries if session else 0,
        tuple(dict.fromkeys(notes)),
        _live_rows(plan),
        frozenset(i.uuid for i in (*fan.tracks, *fan.vias) if i.uuid) if fan else frozenset(),
        fan.misses if fan else (),
        _fanout_pads(static, fan),
        dict(session.units) if session else dict.fromkeys(SHARES, 0),
        session.key if session else Key(open=0),
        _lns_stats(session),
        zone_plan,
        session.zone_relaxed if session else 0,
        tuple(session.relaxed) if session else (),
    )


def _lns_stats(session: Session | None) -> dict[str, int | str] | None:
    if session is None or not session.lns:
        return None
    s = session.lns_stats
    return {
        "steps": s.get("steps", 0),
        "accepts": s.get("accepts", 0),
        "lateral": s.get("lateral", 0),
        "refused": s.get("refused", 0),
        "end": END_NAMES[s.get("end", 0)] or "empty",
    }


def _fanout_pads(static: BoardStatic, fan: FanoutResult | None) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    if fan is None:
        return out
    for ref, uuid in fan.via_of.items():
        fp = static.footprints[ref.fp]
        out[(f"{fp.ref}.{fp.pads[ref.pad].number}", fp.key)] = uuid
    return out


def _used_layers(copper: Sequence[str], tracks: Sequence[Track], poured: Sequence[str]) -> tuple[str, ...]:
    used = {t.layer for t in tracks} | set(poured)
    return tuple(name for name in copper if name in used)
