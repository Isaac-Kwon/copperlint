"""The routing plan: which nets, by which method, at which width, in which order.

Read from the command-line style options and the ``routing`` section of the intent (approved entries;
proposed ones only when asked). Pure and deterministic.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, cast

from copperlint.copper import CopperModel
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.intent.dru import DEFAULT_COPPER_NM, DEFAULT_DELTA_T_C, K_EXTERNAL, K_INTERNAL, WIDTH_STEP_NM
from copperlint.rules.builtin._ipc_width import dec, ipc2221_width_nm
from copperlint.rules.builtin._mixed import expand_nets
from copperlint.solver.pour import blocked_layers
from copperlint.solver.route.budget import SHARES
from copperlint.solver.route.planes import PlaneMap, build_plane_map
from copperlint.solver.wire import WireRules, derive_wire_groups

DEFAULT_VIA: Final = (600_000, 300_000)
"""Via diameter and drill (nm) when the caller gives none."""

TRACE: Final = "trace"
POUR: Final = "pour"


@dataclass(frozen=True, slots=True)
class RouteOptions:
    nets: tuple[str, ...] | None = None
    """Nets in scope. None: the union of the intent's routing entries, or every net when there are none."""
    exclude_nets: tuple[str, ...] = ()
    pour: tuple[str, ...] = ()
    pour_layers: tuple[str, ...] = ()
    """Default: the last copper layer."""
    layers: tuple[str, ...] = ()
    """Track layers. Default: the routing entries' layers, else every copper layer."""
    include_proposed: bool = False
    seed: int = 0
    """Seeds the large-neighbourhood search; without ``lns`` it has no effect on the result."""
    lns: bool = False
    """Large-neighbourhood search on the open nets, with the exact check between rounds."""
    budget: int = 0
    """Expansions for the whole run; 0 is no cap."""
    units: int = 0
    """The same budget under its v2 name (work units, staged); ``budget`` wins when both are set."""
    shares: Mapping[str, int] = field(default_factory=lambda: {})
    """Stage -> share of the units left, in thousandths, over ``budget.SHARES`` (keys: negotiate, legal,
    ripup, retry, joins)."""
    pitch: int = 0
    iterations: int = 0
    via_cost: int = 0
    vias: Mapping[str, tuple[int, int]] = field(default_factory=lambda: {})
    """Net -> (via diameter, drill) of its net class."""
    default_via: tuple[int, int] = DEFAULT_VIA
    trace_only: bool = False
    """Route every net with tracks: the repair of a poured net the refilled zone does not close."""
    zones: str | None = None
    """Partition zones: ``off``, ``cost`` or ``wall``; None takes the intent's ``zone_mode`` (default off)."""
    yield_by_speed: str | None = None
    """Who gives way where the zones leave a conflict: ``analog_first``, ``faster``, ``slower`` or ``off``;
    None takes the intent's ``yield_by_speed`` (default ``analog_first``). Read only when a zone is built."""
    detour_reference: str | None = None
    """``on`` or ``off``: with a zone built, fast and medium nets pay the reference-plane costs the lint
    reports (RET-PATH gaps, RET-VIA layer changes, STACK-REF layers); None takes the intent's
    ``detour_reference`` (default ``on``)."""

    def __post_init__(self) -> None:
        if self.zones not in (None, "off", "cost", "wall"):
            raise ValueError(f"route zones {self.zones!r}: one of off, cost, wall")
        if self.yield_by_speed not in (None, "analog_first", "faster", "slower", "off"):
            raise ValueError(f"route yield {self.yield_by_speed!r}: one of analog_first, faster, slower, off")
        if self.detour_reference not in (None, "on", "off"):
            raise ValueError(f"route detour reference {self.detour_reference!r}: one of on, off")
        for stage, share in self.shares.items():
            if stage not in SHARES or not 0 <= share <= 1000:
                raise ValueError(
                    f"route share {stage}={share}: the stages are {', '.join(SHARES)} and a share is 0..1000"
                )


@dataclass(frozen=True, slots=True)
class PlanNet:
    name: str
    method: str
    width: int
    clearance: int
    via: int
    drill: int
    tier: int
    hpwl: int
    pour_layers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RoutingPlan:
    nets: tuple[PlanNet, ...]
    """In routing order."""
    layers: tuple[str, ...]
    """Track layers in stack order."""
    pitch: int
    """0: derive from the classes."""
    iterations: int
    via_cost: int
    budget: int
    notes: tuple[str, ...]
    planes: PlaneMap = field(default_factory=PlaneMap)
    """Inner plane layers; empty on boards with fewer than four copper layers."""
    fanout_max: int = 0
    """Furthest a fanout via may sit from its pad (nm); 0: the default."""
    terms_off: Mapping[str, frozenset[str]] = field(default_factory=lambda: dict[str, frozenset[str]]())
    """Per lint rule id, the nets a routing entry's ``terms`` switch that rule's router term off for (the
    nets of the entry's scope; of two entries that name a net and a rule, the later by id decides). Only
    rules with a net switched off are listed."""


def _map(x: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", x) if isinstance(x, Mapping) else {}


def _entries(intent: Mapping[str, Any], section: str, statuses: Sequence[str]) -> list[Mapping[str, Any]]:
    raw: Any = intent.get(section)
    if not isinstance(raw, list):
        return []
    found = [_map(e) for e in cast("list[object]", raw)]
    return sorted((e for e in found if e.get("status") in statuses), key=lambda e: str(e.get("id")))


def _strs(x: object) -> list[str]:
    return [str(v) for v in cast("list[object]", x)] if isinstance(x, list) else []


def _fab_nm(fab: Mapping[str, Any], key: str) -> int:
    v: Any = _map(_map(fab.get("values")).get(key)).get("hard_min")
    return mm_to_nm(v) if isinstance(v, int | float) else 0


def make_plan(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    rules: WireRules,
    model: CopperModel,
    options: RouteOptions,
) -> RoutingPlan:
    notes: list[str] = []
    copper = model.layers
    statuses = ("approved", "proposed") if options.include_proposed else ("approved",)
    entries = _entries(intent, "routing", statuses)
    known = {n.name for n in static.nets}

    classes = _entries(intent, "net_classes", ("approved",))
    class_nets = {str(e.get("id")): _strs(e.get("nets")) for e in classes}
    group_nets: dict[str, set[str]] = {}
    critical_group: set[str] = set()
    for g in derive_wire_groups(static, placement, routing, intent, facts):
        lead = {p.net for p in static.footprints[g.lead].pads if p.net}
        rest = {p.net for m in g.members if m != g.lead for p in static.footprints[m].pads if p.net}
        group_nets[g.id] = lead | rest
        if g.id.startswith(("decap:", "xtal:")):
            critical_group |= lead & rest

    # scope, per-net settings and track layers from the entries
    scope: set[str] = set()
    per_net: dict[str, Mapping[str, Any]] = {}
    claimed: dict[tuple[str, str], tuple[object, str]] = {}
    entry_layers: set[str] = set()
    params: dict[str, Any] = {}
    switch: dict[str, dict[str, bool]] = {}
    for e in entries:
        eid = str(e.get("id"))
        sc = _map(e.get("scope"))
        named: set[str] = set()
        if sc.get("nets") == "all":
            named |= known
        else:
            named |= set(_strs(sc.get("nets")))
        for cid in _strs(sc.get("net_classes")):
            named |= set(class_nets.get(cid, []))
        for gid in _strs(sc.get("groups")):
            named |= group_nets.get(gid, set())
        scope |= named - set(_strs(sc.get("exclude_nets")))
        for rid, value in sorted(_map(e.get("terms")).items()):
            for net in (named - set(_strs(sc.get("exclude_nets")))) & known:
                switch.setdefault(str(rid), {})[net] = value == "off"
        entry_layers |= set(_strs(e.get("layers")))
        params.update(_map(e.get("params")))
        for item in cast("list[object]", e.get("nets") or []):
            row = _map(item)
            net = str(row.get("net"))
            per_net[net] = {**per_net.get(net, {}), **row}
            if e.get("status") != "approved":
                continue
            for key in ("method", "layers"):
                if key not in row or (key == "method" and row[key] == "auto"):
                    continue
                value: object = tuple(sorted(_strs(row[key]))) if key == "layers" else row[key]
                first = claimed.setdefault((net, key), (value, eid))
                if first[0] != value:
                    raise ValueError(f"routing entries {first[1]} and {eid} give net {net} different {key}")
    if options.nets is not None:
        scope = known if "all" in options.nets else set(options.nets)
        for name in sorted(scope - known):
            notes.append(f"net {name}: not on the board")
    elif not entries:
        scope = set(known)
    scope = (scope & known) - set(options.exclude_nets)

    planes, plane_notes = build_plane_map(
        static, placement, routing, intent, facts, model, include_proposed=options.include_proposed
    )
    notes.extend(plane_notes)
    asked = set(options.layers) or entry_layers
    usage = {s.name: s.usage for s in static.stackup.layers if s.kind == "copper"}
    keep = {n for n in planes.layers if usage.get(n) == "mixed" or n in asked}
    wanted = asked or set(copper) - (set(planes.layers) - keep)
    layers = tuple(n for n in copper if n in wanted)
    if not layers:
        raise ValueError("no track layer: none of the named layers is a copper layer of the board")

    facts_kind = {str(n.get("name")): str(n.get("kind")) for n in facts.get("nets", [])}
    ground = {n for n, k in facts_kind.items() if k == "ground"}
    power = {n for n, k in facts_kind.items() if k == "power"}
    critical: set[str] = set()
    current: dict[str, float] = {}
    for e in classes:
        nets = _strs(e.get("nets"))
        kind = e.get("kind")
        if kind == "ground":
            ground |= set(nets)
        if kind == "power":
            power |= set(nets)
        if e.get("critical") is True or kind == "clock":
            critical |= set(nets)
        amps: Any = e.get("max_current_a")
        if isinstance(amps, int | float):
            for n in nets:
                current[n] = max(current.get(n, 0.0), float(amps))
    for e in _entries(intent, "ground_domains", ("approved",)):
        for d in cast("list[object]", e.get("domains") or []):
            ground |= set(expand_nets(static, _map(d).get("nets")))
    critical |= {n for n, row in per_net.items() if row.get("critical") is True}

    routable = sorted(n for n in scope if len(model.net_pads(n)) >= 2)

    # pour nets claim their layers: named ones first, then the net with the most pads
    method: dict[str, str] = {}
    pour_on: dict[str, tuple[str, ...]] = {}
    taken: set[str] = set()
    default_pour = tuple(options.pour_layers) or (copper[-1],)
    for net in sorted(routable, key=lambda n: (n not in options.pour, -len(model.net_pads(n)), n)):
        row = per_net.get(net, {})
        how = str(row.get("method", "auto"))
        assigned = _strs(row.get("layers"))
        prow = planes.row_for_net(net)
        if prow is not None and not options.trace_only and how in ("auto", POUR):
            # a plane net rides its plane; region nets share the layer of their plane
            if prow.source != "board_zone" and prow.layer in blocked_layers(routing, (prow.layer,)):
                notes.append(f"net {net}: plane layer {prow.layer} is blocked, so it is routed with tracks")
                how = TRACE
            else:
                pour_on[net] = (prow.layer,)
                method[net] = POUR
                continue
        elif (
            how == "auto" and planes and net in ground and net not in options.pour and not options.pour_layers
        ):
            how = TRACE
        if how == "auto":
            if net in options.pour or net in ground or (net in power and len(copper) >= 4 and assigned):
                how = POUR
            else:
                how = TRACE
        if options.trace_only:
            how = TRACE
        if how == POUR:
            want = tuple(n for n in copper if n in set(assigned or default_pour))
            blocked = blocked_layers(routing, want)
            free = tuple(n for n in want if n not in taken and n not in blocked)
            if free:
                taken |= set(free)
                pour_on[net] = free
            else:
                notes.append(f"net {net}: no free pour layer, so it is routed with tracks")
                how = TRACE
        method[net] = how

    copper_nm = next(
        (s.thickness for s in static.stackup.layers if s.kind == "copper" and s.thickness),
        DEFAULT_COPPER_NM,
    )
    inner = any(0 < model.layer_index[n] < len(copper) - 1 for n in layers)
    min_drill, ring = _fab_nm(fab, "min_via_drill"), _fab_nm(fab, "min_annular_ring")
    out: list[PlanNet] = []
    for net in routable:
        row = per_net.get(net, {})
        rule = rules.for_net(net)
        given: Any = row.get("width_mm")
        width = mm_to_nm(given) if isinstance(given, int | float) else rule.width
        width = max(width, rules.min_width)
        if current.get(net, 0) > 0:
            k = K_INTERNAL if inner else K_EXTERNAL
            need = ipc2221_width_nm(dec(current[net]), dec(DEFAULT_DELTA_T_C), copper_nm, k)
            width = max(width, -(-need // WIDTH_STEP_NM) * WIDTH_STEP_NM)
        via, drill = options.vias.get(net, options.default_via)
        drill = max(drill, min_drill)
        via = max(via, drill + 2 * ring)
        tier = 0 if method[net] == POUR else 1 if net in critical else 2 if net in critical_group else 3
        pts = [model.pad(r).center for r in model.net_pads(net)]
        hpwl = max(p[0] for p in pts) - min(p[0] for p in pts)
        hpwl += max(p[1] for p in pts) - min(p[1] for p in pts)
        on = pour_on.get(net, ())
        out.append(PlanNet(net, method[net], width, rule.clearance, via, drill, tier, hpwl, on))
    out.sort(key=lambda n: (n.tier, n.hpwl, n.name))

    pitch_mm: Any = params.get("grid_pitch_mm")
    pitch = options.pitch or (mm_to_nm(pitch_mm) if isinstance(pitch_mm, int | float) else 0)
    return RoutingPlan(
        tuple(out),
        layers,
        pitch,
        options.iterations or int(params.get("iterations", 0)),
        options.via_cost or int(params.get("via_cost", 0)),
        options.budget or options.units or int(params.get("budget", 0)),
        tuple(notes),
        planes,
        mm_to_nm(fan_mm) if isinstance(fan_mm := params.get("fanout_max_mm"), int | float) else 0,
        {
            rid: frozenset(n for n, gone in nets.items() if gone)
            for rid, nets in sorted(switch.items())
            if any(nets.values())
        },
    )
