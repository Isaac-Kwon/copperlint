"""Plane layers of a multi-layer board: which inner copper layer holds which ground or power plane.

Pure and deterministic. Rows come in stack order. Sources, first match wins: an approved ``routing.planes``
entry (``intent:<id>``), then the board's own zones (``board_zone``: the existing zones of one ground or
power net cover at least half of the outline on an inner layer), then on four or more copper layers the
default stack SIG / GND / PWR / SIG (``layer_usage`` when the stack-up marks inner layers ``power``, else
``default``).
Fewer than four copper layers give an empty map.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

from copperlint.copper import CopperModel
from copperlint.core.geometry import area2
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing
from copperlint.rules.builtin._mixed import expand_nets
from copperlint.solver.pour import read_partitions

GROUND: Final = "ground"
POWER: Final = "power"
BOARD_ZONE_SHARE: Final = (1, 2)
"""A board zone makes a plane when it covers at least this fraction of the outline area."""


@dataclass(frozen=True, slots=True)
class PlaneRow:
    layer: str
    net: str
    role: str
    """``ground`` or ``power``."""
    regions: tuple[tuple[str, str], ...] = ()
    """``(partition id, net)``: partner nets that ride on this layer inside their partition."""
    source: str = "default"
    """``intent:<id>``, ``board_zone``, ``layer_usage`` or ``default``."""


@dataclass(frozen=True, slots=True)
class PlaneMap:
    """One row per inner copper layer that holds a plane, in stack order. Empty: no plane."""

    rows: tuple[PlaneRow, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.rows)

    @property
    def layers(self) -> tuple[str, ...]:
        return tuple(r.layer for r in self.rows)

    def row_for_layer(self, layer: str) -> PlaneRow | None:
        return next((r for r in self.rows if r.layer == layer), None)

    def row_for_net(self, net: str) -> PlaneRow | None:
        """The row whose own net, or one of whose region nets, is ``net``."""
        for r in self.rows:
            if r.net == net or any(n == net for _, n in r.regions):
                return r
        return None

    def plane_nets(self) -> tuple[str, ...]:
        """Every net that rides a plane (own and region nets), sorted."""
        return tuple(sorted({n for r in self.rows for n in (r.net, *(n for _, n in r.regions))}))

    def nets_of(self, row: PlaneRow) -> tuple[str, ...]:
        """The row's own net first, then its region nets by partition id."""
        return (row.net, *(n for _, n in row.regions))


def _map(x: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", x) if isinstance(x, Mapping) else {}


def _outline_area2(placement: Placement) -> int:
    o = placement.outline
    return abs(area2(o.outer)) - sum(abs(area2(h)) for h in o.holes)


def build_plane_map(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    facts: Mapping[str, Any],
    model: CopperModel,
    *,
    include_proposed: bool = False,
) -> tuple[PlaneMap, tuple[str, ...]]:
    """The plane map and notes. ``ValueError`` when two approved entries give one layer different nets."""
    copper = model.layers
    if len(copper) < 4:
        return PlaneMap(), ()
    notes: list[str] = []
    inner = copper[1:-1]
    kinds = {str(n.get("name")): str(n.get("kind")) for n in facts.get("nets", [])}
    ground = {n for n, k in kinds.items() if k == "ground"}
    power = {n for n, k in kinds.items() if k == "power"}
    classes = [_map(e) for e in cast("list[object]", intent.get("net_classes") or [])]
    for e in sorted(classes, key=lambda c: str(c.get("id"))):
        if e.get("status") != "approved":
            continue
        nets = [str(x) for x in cast("list[object]", e.get("nets") or [])]
        if e.get("kind") == "ground":
            ground |= set(nets)
        elif e.get("kind") == "power":
            power |= set(nets)
    known = {n.name for n in static.nets}
    ground &= known
    power &= known

    def role_of(net: str) -> str | None:
        return GROUND if net in ground else POWER if net in power else None

    rows: dict[str, PlaneRow] = {}

    # (1) approved routing.planes
    statuses = ("approved", "proposed") if include_proposed else ("approved",)
    entries = sorted(
        (_map(e) for e in cast("list[object]", intent.get("routing") or [])),
        key=lambda e: str(e.get("id")),
    )
    owner: dict[str, tuple[str, str]] = {}
    for e in entries:
        if e.get("status") not in statuses:
            continue
        eid = str(e.get("id"))
        for item in cast("list[object]", e.get("planes") or []):
            row = _map(item)
            layer, net = str(row.get("layer")), str(row.get("net"))
            if layer not in inner:
                notes.append(f"routing {eid}: plane layer {layer} is not an inner copper layer")
                continue
            if net not in known:
                notes.append(f"routing {eid}: plane net {net} is not on the board")
                continue
            if layer in owner and owner[layer][0] != net:
                raise ValueError(
                    f"routing entries {owner[layer][1]} and {eid} give plane layer {layer} different nets"
                )
            owner[layer] = (net, eid)
            role = str(row.get("role") or role_of(net) or GROUND)
            rows[layer] = PlaneRow(layer, net, role, (), f"intent:{eid}")

    # (2) board zones that cover at least half of the outline
    total = _outline_area2(placement)
    if not rows and total > 0:
        for layer in inner:
            cover: dict[str, int] = {}
            for z in routing.zones:
                if z.teardrop or z.net is None or layer not in z.layers or role_of(z.net) is None:
                    continue
                cover[z.net] = cover.get(z.net, 0) + abs(area2(z.outline))
            hits = sorted(
                ((n, a) for n, a in cover.items() if a * BOARD_ZONE_SHARE[1] >= total * BOARD_ZONE_SHARE[0]),
                key=lambda t: (-t[1], t[0]),
            )
            if hits:
                net = hits[0][0]
                rows[layer] = PlaneRow(layer, net, role_of(net) or GROUND, (), "board_zone")

    # (3) default stack
    if not rows:
        usage = {s.name: s.usage for s in static.stackup.layers if s.kind == "copper"}
        marked = [n for n in inner if usage.get(n) == "power"]
        slots = (marked + [n for n in inner if n not in marked])[:2]
        slots.sort(key=inner.index)
        source = "layer_usage" if marked else "default"
        slots_ordered = [n for n in inner if n in slots]
        nearest = sorted(slots_ordered, key=lambda n: model.layer_index[n])
        pads = {n: len(model.net_pads(n)) for n in sorted(ground | power)}
        gnd = sorted((n for n in ground if pads.get(n, 0) >= 2), key=lambda n: (-pads[n], n))
        smd: dict[str, int] = {}
        for n in sorted(power):
            smd[n] = sum(
                1 for r in model.net_pads(n) if static.footprints[r.fp].pads[r.pad].kind is PadKind.SMD
            )
        pwr = sorted((n for n in power if smd.get(n, 0) >= 2 and n not in ground), key=lambda n: (-smd[n], n))
        if gnd and nearest:
            rows[nearest[0]] = PlaneRow(nearest[0], gnd[0], GROUND, (), source)
        if pwr and len(nearest) > 1:
            rows[nearest[1]] = PlaneRow(nearest[1], pwr[0], POWER, (), source)

    if not rows:
        return PlaneMap(), tuple(notes)

    # regions: partner nets of an approved two-domain entry ride the ground plane when a partition splits
    out: list[PlaneRow] = []
    parts, _ = read_partitions(static, placement, intent, 0)
    split = [p for p in parts if p.ground_policy == "split_at_boundary"]
    for layer in copper:
        row = rows.get(layer)
        if row is None:
            continue
        regions: list[tuple[str, str]] = []
        if row.role == GROUND and split:
            for p in split:
                net = _partner(static, model, intent, row.net, p.kind)
                if net is not None:
                    regions.append((p.id, net))
        out.append(PlaneRow(row.layer, row.net, row.role, tuple(sorted(regions)), row.source))
    return PlaneMap(tuple(out)), tuple(notes)


def _partner(
    static: BoardStatic, model: CopperModel, intent: Mapping[str, Any], primary: str, kind: str
) -> str | None:
    """The net of the domain with role ``kind`` in an approved ground_domains entry that holds ``primary``."""
    entries = sorted(
        (_map(e) for e in cast("list[object]", intent.get("ground_domains") or [])),
        key=lambda e: str(e.get("id")),
    )
    for e in entries:
        if e.get("status") != "approved":
            continue
        domains: list[tuple[str | None, list[str]]] = []
        for d in cast("Sequence[object]", e.get("domains") or []):
            dm = _map(d)
            role = dm.get("role")
            nets = expand_nets(static, dm.get("nets"))
            if nets:
                domains.append((role if isinstance(role, str) else None, nets))
        if len(domains) < 2 or not any(primary in ns for _, ns in domains):
            continue
        own = [ns for role, ns in domains if role == kind]
        if len(own) != 1 or primary in own[0]:
            return None
        return sorted(own[0], key=lambda n: (-len(model.net_pads(n)), n))[0]
    return None
