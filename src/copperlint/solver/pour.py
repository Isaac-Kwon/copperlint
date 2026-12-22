"""Ground pour planning: copper zones of one net, split keepouts along partition boundaries, stitching vias.

Pure planning (no KiCad, network or file writing): board model in, the zones, rule areas and vias to add
out. Nothing is moved; only copper (and copper-pour keepouts) is added. Everything is integer nm in the
board-local frame; ``origin`` turns positions into KiCad board coordinates only where an id is derived
from them, so a rerun on a translated board gives the same layout and a rerun in place the same ids.

Zones (``plan_pour``)
---------------------
* one zone per pour layer named ``copperlint:pour:<net>:<layer>``: the board's outer outline, priority 0,
  thermal pad connection, islands always removed, clearance and minimum width from the net's rules;
* policy ``split`` with one ground net: keepout rule areas ``copperlint:split:<partition id>:<k>`` (no copper
  pour; tracks, vias, pads and footprints allowed) along the partition's region boundary, ``split_gap`` wide,
  left open where the boundary passes a boundary component (its courtyard box grown by ``bridge_margin``:
  the bridge windows GND-POLICY uses);
* policy ``split`` with two ground nets (an approved ``ground_domains`` entry whose domains hold the named
  nets): the partition's own ground net (the domain whose role is the partition's kind) gets a zone on the
  region polygon at priority 1, ``copperlint:pour:<net>:<layer>:<partition id>``; the other net keeps the
  board zone at priority 0. A domain net that was not named on the command line is never poured.

A partition's region is its ``region_mm`` polygon, else the convex hull of its members' courtyards (boundary
components excluded). Policy ``auto`` is ``split`` when an approved partition asks for
``split_at_boundary``, else ``solid``.

Stitching (``plan_stitching``)
------------------------------
Candidates on a grid of ``pitch`` anchored at the outline's bounding-box minimum, then (when asked) an edge
fence: points along the outer outline at the fence pitch, ``fence_inset`` inside. A candidate becomes a
through via of the net when

* it lies inside a fill piece of the net on every pour layer, at least via radius + clearance from that
  piece's edge;
* no copper of another net, no drilled hole, no board edge is closer than the usual clearances on any layer
  the via spans (the obstacle index of local wiring, ``solver.wire``), and no pad of any net is within via
  radius + clearance;
* no rule area forbids vias there, and no via of the net (existing or placed earlier in this run) lies
  within half the pitch.

Via ids are ``uuid5`` of (``copperlint:stitch``, net, x, y) in board coordinates, so a later run can tell its
own vias from the person's: a via whose id does not recompute from its own net and position is not ours.
"""

from __future__ import annotations

import math
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any, Final, Protocol, cast

from copperlint.copper import CopperModel, Ring
from copperlint.copper.ids import STITCH_KEY, stitch_uuid
from copperlint.copper.kernels import capsule_polygon_overlap, idist, pt_seg_d2n
from copperlint.copper.values import PadRef
from copperlint.core.model import BoardStatic, Placement, Polygon, Routing, Via
from copperlint.core.units import div_round, mm_to_nm
from copperlint.rules.builtin._mixed import expand_nets
from copperlint.rules.builtin._soft_common import approved, convex_hull, poses
from copperlint.rules.builtin.part_ad import cy_polys
from copperlint.rules.tokens import resolve_token
from copperlint.solver.wire import Obstacles, WireRules

Pt = tuple[int, int]
Box = tuple[int, int, int, int]

POUR_PREFIX: Final = "copperlint:pour:"
SPLIT_PREFIX: Final = "copperlint:split:"

DEFAULT_VIA_SIZE_NM: Final = 600_000
DEFAULT_VIA_DRILL_NM: Final = 300_000
DEFAULT_MIN_THICKNESS_NM: Final = 250_000
DEFAULT_THERMAL_GAP_NM: Final = 500_000
DEFAULT_THERMAL_BRIDGE_NM: Final = 500_000
DEFAULT_SPLIT_GAP_NM: Final = 1_000_000
DEFAULT_BRIDGE_MARGIN_NM: Final = 1_000_000
DEFAULT_PITCH_NM: Final = 10_000_000
DEFAULT_FENCE_BAND_NM: Final = 2_000_000
DEFAULT_ER_MILLI: Final = 4_200
SPEED_OF_LIGHT_NM_PER_S: Final = 299_792_458 * 10**9

POLICIES: Final = ("auto", "solid", "split")

_ZONE_NS: Final = uuid.UUID("0b8f3f0e-5a7d-4c1e-9c3a-6d2f4e8a1b57")


def item_uuid(name: str) -> str:
    """Id of a zone or rule area this tool writes, from its name."""
    return str(uuid.uuid5(_ZONE_NS, name))


def fence_pitch(max_freq_khz: int, er_milli: int = DEFAULT_ER_MILLI) -> int:
    """lambda / 20 in nm with lambda = c / (f * sqrt(er)), integer arithmetic."""
    if max_freq_khz <= 0 or er_milli <= 0:
        raise ValueError("frequency and permittivity must be positive")
    f_hz = max_freq_khz * 1000
    # lambda^2 = c^2 * 1000 / (f^2 * er_milli)
    lam2 = SPEED_OF_LIGHT_NM_PER_S**2 * 1000 // (f_hz * f_hz * er_milli)
    return math.isqrt(lam2) // 20


# --------------------------------------------------------------------------- partitions


@dataclass(frozen=True, slots=True)
class Partition:
    id: str
    kind: str
    ground_policy: str
    region: tuple[Pt, ...]
    region_source: str  # "region_mm" | "courtyards"
    bridges: tuple[Box, ...]
    bridge_refs: tuple[str, ...]


def _strings(e: Mapping[str, Any], key: str) -> list[str]:
    raw: Any = e.get(key)
    return [str(t) for t in cast("list[object]", raw)] if isinstance(raw, list) else []


def read_partitions(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], bridge_margin: int
) -> tuple[list[Partition], list[str]]:
    """Approved partitions that carry a ground policy, by id, with their region and bridge windows."""
    out: list[Partition] = []
    notes: list[str] = []
    pose = poses(placement)
    ox, oy = static.origin
    entries = sorted(approved(intent.get("partitions")), key=lambda e: str(e.get("id")))
    for e in entries:
        policy = e.get("ground_policy")
        if policy not in ("split_at_boundary", "solid_partitioned"):
            continue
        pid = str(e.get("id"))
        boundary: list[int] = []
        for tok in _strings(e, "boundary_components"):
            row = resolve_token(static, intent, tok)
            if row is None:
                notes.append(f"partition {pid}: boundary component {tok!r} names no single part")
            elif row not in boundary:
                boundary.append(row)
        members: list[int] = []
        for tok in _strings(e, "components"):
            row = resolve_token(static, intent, tok)
            if row is None:
                notes.append(f"partition {pid}: component {tok!r} names no single part")
            elif row not in boundary and row not in members:
                members.append(row)
        raw: Any = e.get("region_mm")
        region: list[Pt] = []
        source = "region_mm"
        if isinstance(raw, list) and len(cast("list[object]", raw)) >= 3:
            pairs = cast("list[tuple[float, float]]", raw)
            region = [(mm_to_nm(float(x)) - ox, mm_to_nm(float(y)) - oy) for x, y in pairs]
        else:
            source = "courtyards"
            pts = [
                (int(a), int(b))
                for r in sorted(members)
                for poly in cy_polys(static.footprints[r], pose[r])
                for a, b in poly.pts.tolist()
            ]
            region = convex_hull(pts)
        if len(region) < 3:
            notes.append(f"partition {pid}: no region (no region_mm and no placed member courtyards)")
            continue
        boxes: list[Box] = []
        for r in sorted(boundary):
            polys = cy_polys(static.footprints[r], pose[r])
            if not polys:
                continue
            xs = [int(p[0]) for poly in polys for p in poly.pts.tolist()]
            ys = [int(p[1]) for poly in polys for p in poly.pts.tolist()]
            boxes.append(
                (
                    min(xs) - bridge_margin,
                    min(ys) - bridge_margin,
                    max(xs) + bridge_margin,
                    max(ys) + bridge_margin,
                )
            )
        out.append(
            Partition(
                pid,
                str(e.get("kind", "other")),
                str(policy),
                tuple(region),
                source,
                tuple(boxes),
                tuple(static.footprints[r].ref for r in sorted(boundary)),
            )
        )
    return out, notes


def choose_policy(requested: str, partitions: Sequence[Partition]) -> str:
    """``solid`` or ``split``: ``auto`` follows the approved partitions (none: solid)."""
    if requested not in POLICIES:
        raise ValueError(f"unknown policy {requested!r}")
    if requested != "auto":
        return requested
    return "split" if any(p.ground_policy == "split_at_boundary" for p in partitions) else "solid"


# --------------------------------------------------------------------------- zones


@dataclass(frozen=True, slots=True)
class PourZone:
    """A copper zone to add (board-local frame)."""

    name: str
    net: str
    layer: str
    outline: tuple[Pt, ...]
    priority: int
    clearance: int
    min_thickness: int
    thermal_gap: int
    thermal_bridge: int
    uuid: str
    kind: str = "board"  # "board" | "region"
    partition: str | None = None


@dataclass(frozen=True, slots=True)
class SplitArea:
    """A keepout rule area to add: no copper pour, everything else allowed (board-local frame)."""

    name: str
    partition: str
    layers: tuple[str, ...]
    outline: tuple[Pt, ...]
    uuid: str


@dataclass(frozen=True, slots=True)
class PourSettings:
    nets: tuple[str, ...]
    """Nets named by the person; the first that is not a partition's own ground net gets the board zone."""
    layers: tuple[str, ...]
    policy: str = "auto"
    clearance: int = 200_000
    min_thickness: int = DEFAULT_MIN_THICKNESS_NM
    thermal_gap: int = DEFAULT_THERMAL_GAP_NM
    thermal_bridge: int = DEFAULT_THERMAL_BRIDGE_NM
    split_gap: int = DEFAULT_SPLIT_GAP_NM
    bridge_margin: int = DEFAULT_BRIDGE_MARGIN_NM
    net_clearance: Mapping[str, int] = field(default_factory=lambda: {})
    """Per-net clearance where it differs from ``clearance``."""


@dataclass(frozen=True, slots=True)
class PourPlan:
    zones: tuple[PourZone, ...]
    areas: tuple[SplitArea, ...]
    policy: str
    partitions: tuple[Partition, ...]
    region_nets: tuple[tuple[str, str], ...]
    """``(partition id, net)`` for the partitions poured with their own ground net."""
    notes: tuple[str, ...]
    fallback: tuple[tuple[str, str], ...] = ()
    """``(layer, net)`` of plane rows that got no zone (``plan_planes``): the net falls back to tracks."""


def _region_net(
    static: BoardStatic, intent: Mapping[str, Any], part: Partition, named: Sequence[str]
) -> tuple[str | None, str | None]:
    """The partition's own ground net from an approved two-domain ``ground_domains`` entry that holds a
    named net, and why there is none."""
    for e in approved(intent.get("ground_domains")):
        domains: list[tuple[str | None, list[str]]] = []
        raw: Any = e.get("domains")
        for d in cast("list[object]", raw) if isinstance(raw, list) else []:
            if isinstance(d, Mapping):
                dm = cast("Mapping[str, Any]", d)
                role: Any = dm.get("role")
                nets = expand_nets(static, dm.get("nets"))
                if nets:
                    domains.append((role if isinstance(role, str) else None, nets))
        if len(domains) < 2 or not any(n in named for _, ns in domains for n in ns):
            continue
        own = [ns for role, ns in domains if role == part.kind]
        if len(own) != 1:
            return None, f"ground_domains/{e.get('id')}: no single domain with role {part.kind!r}"
        cand = [n for n in own[0] if n in named]
        if not cand:
            return None, f"its ground net {own[0][0]} is not named with --net, so it is not poured"
        return cand[0], None
    return None, None


def _seg_box_interval(a: Pt, b: Pt, box: Box) -> tuple[Fraction, Fraction] | None:
    """Parameter interval of segment ``ab`` inside the closed box (Liang-Barsky, exact)."""
    t0, t1 = Fraction(0), Fraction(1)
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] - box[0]), (dx, box[2] - a[0]), (-dy, a[1] - box[1]), (dy, box[3] - a[1])):
        if p == 0:
            if q < 0:
                return None
            continue
        r = Fraction(q, p)
        if p < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
        if t0 > t1:
            return None
    return (t0, t1) if t0 < t1 else None


def _free_pieces(a: Pt, b: Pt, boxes: Sequence[Box]) -> list[tuple[Fraction, Fraction]]:
    cut = sorted(iv for box in boxes if (iv := _seg_box_interval(a, b, box)) is not None)
    out: list[tuple[Fraction, Fraction]] = []
    pos = Fraction(0)
    for lo, hi in cut:
        if lo > pos:
            out.append((pos, lo))
        pos = max(pos, hi)
    if pos < 1:
        out.append((pos, Fraction(1)))
    return out


def _lerp(a: Pt, b: Pt, t: Fraction) -> Pt:
    return (
        a[0] + div_round((b[0] - a[0]) * t.numerator, t.denominator),
        a[1] + div_round((b[1] - a[1]) * t.numerator, t.denominator),
    )


def split_strips(region: Sequence[Pt], bridges: Sequence[Box], gap: int) -> list[tuple[Pt, ...]]:
    """Rectangles ``gap`` wide centred on the region boundary, open inside the bridge windows. A strip end
    at a region corner is extended by half the gap so neighbouring strips overlap there."""
    half = gap // 2
    out: list[tuple[Pt, ...]] = []
    n = len(region)
    for k in range(n):
        a, b = region[k], region[(k + 1) % n]
        length = idist(a, b)
        if length == 0:
            continue
        dx, dy = b[0] - a[0], b[1] - a[1]
        ux, uy = div_round(dx * half, length), div_round(dy * half, length)
        nx, ny = -uy, ux
        for lo, hi in _free_pieces(a, b, bridges):
            p, q = _lerp(a, b, lo), _lerp(a, b, hi)
            if p == q:
                continue
            if lo == 0:
                p = (p[0] - ux, p[1] - uy)
            if hi == 1:
                q = (q[0] + ux, q[1] + uy)
            out.append(
                (
                    (p[0] + nx, p[1] + ny),
                    (q[0] + nx, q[1] + ny),
                    (q[0] - nx, q[1] - ny),
                    (p[0] - nx, p[1] - ny),
                )
            )
    return out


def blocked_layers(routing: Routing, layers: Sequence[str]) -> dict[str, str]:
    """Layer -> why no board zone can go there: KiCad wants distinct priorities for intersecting zones, and
    a board-wide zone at priority 0 meets every other priority-0 copper zone of the layer (the person's
    zones are never changed)."""
    out: dict[str, str] = {}
    for layer in layers:
        nets = sorted(
            {
                z.net or "(no net)"
                for z in routing.zones
                if not z.teardrop
                and z.priority == 0
                and layer in z.layers
                and not z.name.startswith(POUR_PREFIX)
            }
        )
        if nets:
            out[layer] = f"{layer} already has a priority-0 zone of {', '.join(nets)}"
    return out


def plan_pour(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    settings: PourSettings,
) -> PourPlan:
    """Zones and split keepouts for ``settings`` (see the module docstring)."""
    parts, notes = read_partitions(static, placement, intent, settings.bridge_margin)
    blocked = blocked_layers(routing, settings.layers)
    for layer in settings.layers:
        if layer in blocked:
            notes.append(
                f"{blocked[layer]}: no board zone there (intersecting zones need distinct priorities; "
                "raise the other zone's priority to pour this layer too)"
            )
    policy = choose_policy(settings.policy, parts)
    outline = tuple((int(x), int(y)) for x, y in placement.outline.outer.pts.tolist())
    zones: list[PourZone] = []
    areas: list[SplitArea] = []
    region_nets: list[tuple[str, str]] = []
    keepout_parts: list[Partition] = []
    if policy == "split":
        split_parts = [p for p in parts if p.ground_policy == "split_at_boundary"]
        if not split_parts:
            notes.append("policy split: no approved partition asks for split_at_boundary; nothing is split")
        for p in split_parts:
            net, why = _region_net(static, intent, p, settings.nets)
            if net is not None:
                region_nets.append((p.id, net))
            else:
                if why:
                    notes.append(f"partition {p.id}: {why}; split with keepouts instead")
                keepout_parts.append(p)
    own = {n for _, n in region_nets}
    board_nets = [n for n in settings.nets if n not in own]
    if len(board_nets) != 1:
        raise ValueError(
            "name one ground net for the board pour"
            + (
                " (more than one net needs a two-domain ground_domains entry and a split partition)"
                if board_nets
                else ""
            )
        )

    def clear(net: str) -> int:
        return settings.net_clearance.get(net, settings.clearance)

    board_net = board_nets[0]
    for layer in settings.layers:
        if layer in blocked:
            continue
        name = f"{POUR_PREFIX}{board_net}:{layer}"
        zones.append(
            PourZone(
                name,
                board_net,
                layer,
                outline,
                0,
                clear(board_net),
                settings.min_thickness,
                settings.thermal_gap,
                settings.thermal_bridge,
                item_uuid(name),
            )
        )
    by_id = {p.id: p for p in parts}
    for pid, net in region_nets:
        for layer in settings.layers:
            name = f"{POUR_PREFIX}{net}:{layer}:{pid}"
            zones.append(
                PourZone(
                    name,
                    net,
                    layer,
                    by_id[pid].region,
                    1,
                    clear(net),
                    settings.min_thickness,
                    settings.thermal_gap,
                    settings.thermal_bridge,
                    item_uuid(name),
                    "region",
                    pid,
                )
            )
    for p in keepout_parts:
        for k, strip in enumerate(split_strips(p.region, p.bridges, settings.split_gap)):
            name = f"{SPLIT_PREFIX}{p.id}:{k}"
            areas.append(SplitArea(name, p.id, tuple(settings.layers), strip, item_uuid(name)))
        if not p.bridges:
            notes.append(f"partition {p.id}: no boundary component, so the split has no bridge")
    return PourPlan(tuple(zones), tuple(areas), policy, tuple(parts), tuple(region_nets), tuple(notes))


# --------------------------------------------------------------------------- planes


class _PlaneRow(Protocol):
    """One row of the router's plane map (``solver.route.planes``): an inner layer that holds a plane."""

    @property
    def layer(self) -> str: ...
    @property
    def net(self) -> str: ...
    @property
    def role(self) -> str: ...
    @property
    def regions(self) -> Sequence[tuple[str, str]]: ...


def _plane_rows(plane_map: Any) -> Sequence[_PlaneRow]:
    rows: Any = getattr(plane_map, "rows", plane_map)
    return tuple(rows)


def plan_planes(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    plane_map: Any,
    settings: PourSettings,
) -> PourPlan:
    """Zones and split keepouts for every row of ``plane_map``, one ``plan_pour`` per row, in the given order.

    A ground row passes ``nets = (net, *region nets)`` with the policy ``auto``, so approved partitions
    decide between split keepouts, region zones and one solid plane. A power row without regions is solid.
    Only the clearances, thermal values, split gap and bridge margin of ``settings`` are used. A layer that
    ``blocked_layers`` reports gets a note and no zone, and ``fallback`` lists its ``(layer, net)`` so the
    net can be routed with tracks instead. An empty map gives an empty plan."""
    zones: list[PourZone] = []
    areas: list[SplitArea] = []
    region_nets: list[tuple[str, str]] = []
    fallback: list[tuple[str, str]] = []
    notes: list[str] = []
    parts: tuple[Partition, ...] = ()
    policy = "solid"
    seen: set[str] = set()

    def note(text: str) -> None:
        if text not in notes:
            notes.append(text)

    for row in _plane_rows(plane_map):
        if row.layer in seen:
            note(f"plane layer {row.layer} listed twice: the first row is used")
            continue
        seen.add(row.layer)
        blocked = blocked_layers(routing, (row.layer,))
        if row.layer in blocked:
            note(
                f"{blocked[row.layer]}: no {row.net} plane there (intersecting zones need distinct "
                f"priorities); {row.net} falls back to tracks"
            )
            fallback.append((row.layer, row.net))
            continue
        regions = tuple((str(pid), str(net)) for pid, net in row.regions)
        names = (row.net, *(n for _, n in regions))
        requested = "auto" if row.role == "ground" or regions else "solid"
        sub = replace(settings, nets=names, layers=(row.layer,), policy=requested)
        try:
            made = plan_pour(static, placement, routing, intent, sub)
        except ValueError as e:
            note(f"plane {row.layer} of {row.net}: {e}; the region nets are left out")
            made = plan_pour(static, placement, routing, intent, replace(sub, nets=(row.net,)))
        zones += made.zones
        areas += made.areas
        region_nets += made.region_nets
        for n in made.notes:
            note(n)
        if not parts:
            parts = made.partitions
        if made.policy == "split":
            policy = "split"
    return PourPlan(
        tuple(zones), tuple(areas), policy, parts, tuple(region_nets), tuple(notes), tuple(fallback)
    )


# --------------------------------------------------------------------------- stitching


@dataclass(frozen=True, slots=True)
class StitchSettings:
    net: str
    layers: tuple[str, ...]
    """Pour layers: a via must sit in the net's fill on each of them."""
    via_size: int = DEFAULT_VIA_SIZE_NM
    via_drill: int = DEFAULT_VIA_DRILL_NM
    pitch: int = DEFAULT_PITCH_NM
    fence_pitch: int | None = None
    """Edge fence pitch (None: no fence)."""
    fence_inset: int = DEFAULT_FENCE_BAND_NM // 2
    origin: Pt = (0, 0)


@dataclass(frozen=True, slots=True)
class StitchPlan:
    vias: tuple[Via, ...]
    kinds: tuple[str, ...]
    """``grid`` or ``fence`` per via."""
    candidates: Mapping[str, int]
    rejected: Mapping[str, int]
    """Reason -> count over all candidates."""


def grid_points(outline: Polygon, pitch: int) -> list[Pt]:
    """Grid of ``pitch`` anchored at the outline's bounding-box minimum, row by row."""
    pts = outline.pts
    x0, y0 = int(pts[:, 0].min()), int(pts[:, 1].min())
    x1, y1 = int(pts[:, 0].max()), int(pts[:, 1].max())
    return [(x, y) for y in range(y0, y1 + 1, pitch) for x in range(x0, x1 + 1, pitch)]


def fence_points(outline: Polygon, pitch: int, inset: int) -> list[Pt]:
    """Points every ``pitch`` along the outline (from its first vertex), moved ``inset`` inwards along the
    normal of the edge they fall on (a point on a corner along both normals)."""
    ring = [(int(x), int(y)) for x, y in outline.pts.tolist()]
    n = len(ring)
    if n < 3 or pitch <= 0:
        return []
    inward = 1 if Ring(outline).area2() > 0 else -1
    edges = [(ring[k], ring[(k + 1) % n], idist(ring[k], ring[(k + 1) % n])) for k in range(n)]
    perimeter = sum(e[2] for e in edges)
    out: list[Pt] = []
    k, start = 0, 0
    for s in range(0, perimeter, pitch):
        while k < n - 1 and s >= start + edges[k][2]:
            start += edges[k][2]
            k += 1
        a, b, length = edges[k]
        if length == 0:
            continue
        t = min(s - start, length)
        dx, dy = b[0] - a[0], b[1] - a[1]
        px, py = a[0] + div_round(dx * t, length), a[1] + div_round(dy * t, length)
        px += div_round(-dy * inward * inset, length)
        py += div_round(dx * inward * inset, length)
        if t == 0:  # on a corner: also away from the edge that ends here
            pa, pb, plen = edges[k - 1]
            if plen:
                px += div_round(-(pb[1] - pa[1]) * inward * inset, plen)
                py += div_round((pb[0] - pa[0]) * inward * inset, plen)
        out.append((px, py))
    return out


def _fill_reason(model: CopperModel, layers: Sequence[int], net: str, p: Pt, margin: int) -> str | None:
    """None when ``p`` lies in a fill piece of ``net`` on every layer, ``margin`` clear of its edge."""
    m = margin
    for li in layers:
        holders = [i for i in model.islands_on(li) if i.net == net and i.ring.contains(p) > 0]
        if not holders:
            return "outside the pour"
        if not any(
            all(
                (d := pt_seg_d2n(p, (e[0], e[1]), (e[2], e[3])))[0] >= m * m * d[1]
                for e in isl.ring.edges_in_box(p[0] - m, p[1] - m, p[0] + m, p[1] + m)
            )
            for isl in holders
        ):
            return "near the pour edge"
    return None


def _blocker_reason(why: str) -> str:
    if "outline" in why:
        return "board edge"
    if "forbidden" in why:
        return "keepout"
    return "clearance"


def plan_stitching(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    rules: WireRules,
    settings: StitchSettings,
) -> StitchPlan:
    """Stitching vias of ``settings.net`` (see the module docstring)."""
    model = CopperModel(static, placement, routing)
    obs = Obstacles(static, placement, routing, model, rules)
    net = settings.net
    pour_layers = [li for name in settings.layers if (li := model.layer_of(name)) is not None]
    copper = model.layers
    via_layers = (copper[0], copper[-1])
    size, radius = settings.via_size, settings.via_size // 2
    own = rules.for_net(net)
    reach = radius + own.clearance + rules.margin
    span = model.via_span(Via((0, 0), size, settings.via_drill, via_layers, net=net))
    no_vias = [
        (Ring(a.polygon), {li for li, name in enumerate(copper) if name in a.layers or "*.Cu" in a.layers})
        for a in static.rule_areas
        if "vias" in a.forbids
    ]
    existing: list[Pt] = [v.at for v in routing.vias if v.net == net]
    dummy = (PadRef(-1, -1), PadRef(-1, -1))
    ox, oy = settings.origin

    vias: list[Via] = []
    kinds: list[str] = []
    rejected: Counter[str] = Counter()
    candidates: dict[str, int] = {}

    def near_via(p: Pt, pitch: int) -> bool:
        lim = (pitch // 2) ** 2
        return any((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 < lim for q in existing)

    def near_pad(p: Pt) -> bool:
        for li in span:
            for idx in obs.grids[li].query(p[0] - reach, p[1] - reach, p[0] + reach, p[1] + reach):
                it = obs.items[idx]
                if (
                    it.kind == "pad"
                    and it.ring is not None
                    and capsule_polygon_overlap(p, p, 2 * reach, it.ring)
                ):
                    return True
        return False

    def try_point(p: Pt, kind: str, pitch: int) -> None:
        if near_via(p, pitch):
            rejected["near a via of the net"] += 1
            return
        why = _fill_reason(model, pour_layers, net, p, reach)
        if why is not None:
            rejected[why] += 1
            return
        for li in span:
            blk = obs.blocker(li, (p, p), size, net, dummy)
            if blk is not None:
                rejected[_blocker_reason(blk)] += 1
                return
        if near_pad(p):
            rejected["next to a pad"] += 1
            return
        for ring, layers in no_vias:
            if layers.intersection(span) and capsule_polygon_overlap(p, p, size, ring):
                rejected["keepout"] += 1
                return
        v = Via(p, size, settings.via_drill, via_layers, net=net, uuid=stitch_uuid(net, p[0] + ox, p[1] + oy))
        vias.append(v)
        kinds.append(kind)
        existing.append(p)
        obs.add_via(v)

    grid = grid_points(placement.outline.outer, settings.pitch)
    candidates["grid"] = len(grid)
    for p in grid:
        try_point(p, "grid", settings.pitch)
    if settings.fence_pitch is not None:
        fence = fence_points(placement.outline.outer, settings.fence_pitch, settings.fence_inset)
        candidates["fence"] = len(fence)
        for p in fence:
            try_point(p, "fence", settings.fence_pitch)
    return StitchPlan(tuple(vias), tuple(kinds), candidates, dict(sorted(rejected.items())))


__all__ = [
    "POLICIES",
    "POUR_PREFIX",
    "SPLIT_PREFIX",
    "STITCH_KEY",
    "Partition",
    "PourPlan",
    "PourSettings",
    "PourZone",
    "SplitArea",
    "StitchPlan",
    "StitchSettings",
    "choose_policy",
    "fence_pitch",
    "blocked_layers",
    "fence_points",
    "grid_points",
    "item_uuid",
    "plan_planes",
    "plan_pour",
    "plan_stitching",
    "read_partitions",
    "split_strips",
    "stitch_uuid",
]
