"""How every pad of a poured net joins its zone, and the guard against tombstoning.

A pad on a pour layer gets a thermal relief unless it is an exposed pad or an approved ``routing`` entry
asks for another join; a pad with no copper on a pour layer is joined by its track only. Whatever differs
from the zone's own setting is a KiCad design rule (the body of copperlint's managed block), so no pad of
the board is edited. For small 2-pad parts the copper at the two pads is predicted and, where the sides
differ too much, the thin track is widened at the pad or the spokes of the part are narrowed.

Pure and deterministic.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any, Final, cast

from copperlint.copper import CopperModel
from copperlint.copper.kernels import idist
from copperlint.copper.values import PadRef
from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Placement, Routing, Track, Via
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import tombstone
from copperlint.rules.builtin.via_in_pad import PARAMS as VIA_IN_PAD_PARAMS
from copperlint.rules.builtin.via_in_pad import exposed_pads
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.tokens import resolve_token
from copperlint.solver.pour import PourZone
from copperlint.solver.route.commit import NS_ROUTE
from copperlint.solver.wire import Obstacles, WireRules, _candidates  # pyright: ignore[reportPrivateUsage]

THERMAL: Final = "thermal"
SOLID: Final = "solid"
TRACE: Final = "trace"
TARGET: Final = Fraction(4, 5)
"""Heuristic: the guard aims at this share of the TOMBSTONE limit."""
WIDEN_EXTRA_NM: Final = 100_000
STEP_NM: Final = 10_000
SPOKES: Final = 4
STARVED: Final = "starved"
"""``Join.source`` of a pad the refilled pour left with fewer than two spokes: it gets a track join."""
STARVED_TARGETS: Final = 16
"""Heuristic: nearest same-net attachment points tried per starved pad."""
"""KiCad draws up to four spokes, so this is an upper bound of the thermal contact."""
_UNSAFE: Final = frozenset("'\"\\\r\n")


@dataclass(frozen=True, slots=True)
class Join:
    pad: str
    """``REF.pad``."""
    path: str
    """Symbol path (else uuid) of the part: rules match by reference, the result records both."""
    net: str
    join: str
    source: str
    spoke_width: int | None = None
    gap: int | None = None


@dataclass(frozen=True, slots=True)
class Guard:
    ref: str
    ratio_ppm: int
    action: str
    """``none``, ``widen``, ``spokes`` or ``unresolved``."""
    width: int | None = None


@dataclass(frozen=True, slots=True)
class JoinPlan:
    joins: tuple[Join, ...]
    guards: tuple[Guard, ...]
    zones: tuple[PourZone, ...]
    tracks: tuple[Track, ...]
    rules: str
    """``.kicad_dru`` rules for the managed block; empty when every join is the zone's default."""
    notes: tuple[str, ...]


def _map(x: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", x) if isinstance(x, Mapping) else {}


def _list(x: object) -> list[Any]:
    return cast("list[Any]", x) if isinstance(x, list) else []


@dataclass(frozen=True, slots=True)
class _Ask:
    join: str | None
    spoke: int | None
    source: str


def _asks(
    static: BoardStatic,
    intent: Mapping[str, Any],
    include_proposed: bool,
    notes: list[str],
) -> tuple[dict[str, _Ask], dict[PadRef, _Ask]]:
    """What the ``routing`` entries say: per net, and per pad. Proposed entries never make a solid join."""
    statuses = ("approved", "proposed") if include_proposed else ("approved",)
    nets: dict[str, _Ask] = {}
    pads: dict[PadRef, _Ask] = {}
    entries = [_map(e) for e in _list(intent.get("routing"))]
    for e in sorted(entries, key=lambda e: str(e.get("id"))):
        if e.get("status") not in statuses:
            continue
        eid = str(e.get("id"))

        def ask(row: Mapping[str, Any], what: str) -> _Ask | None:
            join: Any = row.get("join")
            spoke: Any = row.get("spoke_width_mm")
            if join == SOLID and e.get("status") != "approved":  # noqa: B023
                notes.append(f"routing/{eid}: solid join of {what} is only proposed, so it is not used")  # noqa: B023
                join = None
            if join is None and spoke is None:
                return None
            width = mm_to_nm(spoke) if isinstance(spoke, int | float) else None
            return _Ask(None if join is None else str(join), width, f"intent:{eid}")  # noqa: B023

        for raw in _list(e.get("nets")):
            row = _map(raw)
            found = ask(row, str(row.get("net")))
            if found is not None:
                nets[str(row.get("net"))] = found
        for raw in _list(e.get("joins")):
            row = _map(raw)
            token = str(row.get("pad"))
            comp, _, pin = token.partition(".")
            fp_row = resolve_token(static, intent, comp)
            hit = (
                []
                if fp_row is None
                else [
                    PadRef(fp_row, j)
                    for j, p in enumerate(static.footprints[fp_row].pads)
                    if p.number == pin or p.pinfunction == pin
                ]
            )
            if not hit:
                notes.append(f"routing/{eid}: pad {token!r} names no pad of the board")
                continue
            found = ask(row, token)
            if found is not None:
                pads.update(dict.fromkeys(hit, found))
    return nets, pads


def _rule(name: str, constraint: str, condition: str | None = None) -> str:
    where = f' (condition "{condition}")' if condition else ""
    return f'(rule "{name}"{where} (constraint {constraint}))'


def _mm_text(nm: int) -> str:
    return f"{nm_to_mm(nm):g}mm"


def _new_track(
    t: Track, start: tuple[int, int], end: tuple[int, int], width: int, origin: tuple[int, int]
) -> Track:
    a, b = sorted((start, end))
    ox, oy = origin
    key = f"track|{t.net}|{t.layer}|{a[0] + ox},{a[1] + oy}|{b[0] + ox},{b[1] + oy}|{width}"
    return Track(a, b, width, t.layer, t.net, str(uuid.uuid5(NS_ROUTE, key)))


def _widened(
    static: BoardStatic,
    obs: Obstacles,
    model: CopperModel,
    tracks: Sequence[Track],
    ref: PadRef,
    width: int,
    length: int,
) -> tuple[set[int], list[Track]] | None:
    """The new tracks leaving pad ``ref`` with their first ``length`` at ``width``: indices replaced and
    their pieces. None when no new track ends in the pad or a wider piece fails the exact check."""
    pad = model.pad(ref)
    net = static.footprints[ref.fp].pads[ref.pad].net
    if net is None:
        return None
    layers = {model.layers[li] for li in pad.layers}
    mine = [i for i, t in enumerate(tracks) if t.net == net and t.layer in layers]
    replaced: set[int] = set()
    pieces: list[Track] = []
    starts = [
        (i, p, q)
        for i in mine
        for p, q in ((tracks[i].start, tracks[i].end), (tracks[i].end, tracks[i].start))
        if point_in(p, pad.polygon) >= 0 and point_in(q, pad.polygon) < 0
    ] or [
        (i, p, q)
        for i in mine
        for p, q in ((tracks[i].start, tracks[i].end), (tracks[i].end, tracks[i].start))
        if point_in(p, pad.polygon) >= 0
    ]
    for first, p, q in starts:
        i, a, b, left = first, p, q, length
        while i not in replaced:
            t = tracks[i]
            if t.width >= width:
                break
            size = idist(a, b)
            cut = b
            if size > left:
                cut = (
                    a[0] + div_round((b[0] - a[0]) * left, size),
                    a[1] + div_round((b[1] - a[1]) * left, size),
                )
            li = model.layer_of(t.layer)
            if li is None or obs.blocker(
                li, (a, cut), width, net, set(model.net_pads(net)), own_net_holes=True
            ):
                return None
            replaced.add(i)
            pieces.append(_new_track(t, a, cut, width, static.origin))
            if cut != b:
                pieces.append(_new_track(t, cut, b, t.width, static.origin))
            left -= size
            if left <= 0:
                break
            after = [
                j
                for j in mine
                if j != i and tracks[j].layer == t.layer and b in (tracks[j].start, tracks[j].end)
            ]
            if len(after) != 1:
                break
            i = after[0]
            a, b = b, tracks[i].end if tracks[i].start == b else tracks[i].start
    if not replaced:
        return None
    return replaced, pieces


def plan_joins(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    rules: WireRules,
    zones: Sequence[PourZone],
    tracks: Sequence[Track],
    vias: Sequence[Any],
    pour_nets: Collection[str],
    include_proposed: bool = False,
) -> JoinPlan:
    """Joins of the pads of ``pour_nets`` and the guarded tracks. ``routing`` is the input's copper;
    ``zones``, ``tracks`` and ``vias`` are the router's."""
    notes: list[str] = []
    net_asks, pad_asks = _asks(static, intent, include_proposed, notes)
    out_zones = [
        replace(z, thermal_bridge=max(spoke, rules.min_width))
        if (a := net_asks.get(z.net)) is not None and (spoke := a.spoke) is not None
        else z
        for z in zones
    ]
    zone_of = {(z.net, z.layer): z for z in out_zones}
    model = CopperModel(static, placement, routing)

    ctx = with_overrides(RuleContext("VIA-IN-PAD", 1.0, fab), static, intent, VIA_IN_PAD_PARAMS)
    factor = float(ctx.param("ep_area_factor", VIA_IN_PAD_PARAMS))

    joins: dict[tuple[int, str], Join] = {}
    refs: dict[tuple[int, str], list[PadRef]] = {}
    none_pads: set[tuple[int, str]] = set()
    for net in sorted(pour_nets):
        for ref in model.net_pads(net):
            fp = static.footprints[ref.fp]
            number = fp.pads[ref.pad].number
            zone = next(
                (z for li in model.pad(ref).layers if (z := zone_of.get((net, model.layers[li])))), None
            )
            if zone is None:
                join = Join(f"{fp.ref}.{number}", fp.key, net, TRACE, "default")
            else:
                asked = pad_asks.get(ref) or net_asks.get(net)
                kind, source = THERMAL, "default"
                if ref.pad in exposed_pads(fp, factor):
                    kind, source = SOLID, "exposed_pad"
                elif asked is not None:
                    kind, source = asked.join or THERMAL, asked.source
                if kind == "none":
                    none_pads.add((ref.fp, number))
                    notes.append(f"{fp.ref}.{number}: join none, so no track is added for this pad")
                    kind = TRACE
                spoke = gap = None
                if kind == THERMAL:
                    spoke, gap = zone.thermal_bridge, zone.thermal_gap
                    if asked is not None and asked.spoke is not None:
                        spoke, source = max(asked.spoke, rules.min_width), asked.source
                join = Join(f"{fp.ref}.{number}", fp.key, net, kind, source, spoke, gap)
            key = (ref.fp, number)
            refs.setdefault(key, []).append(ref)
            if key not in joins or join.join == SOLID:
                joins[key] = join

    # ------------------------------------------------------------ tombstone guard

    tracks = list(tracks)
    tomb = with_overrides(RuleContext("TOMBSTONE", 1.0, fab, facts=facts), static, intent, tombstone.PARAMS)
    delta = mm_to_nm(float(cast("float", tomb.limit_for("delta_um", tombstone.PARAMS).value)) / 1000)
    floor = mm_to_nm(float(cast("float", tomb.limit_for("c_floor_mm", tombstone.PARAMS).value)))
    after = Routing((*routing.tracks, *tracks), routing.arcs, (*routing.vias, *vias), routing.zones)
    copper = CopperModel(static, placement, after)
    obs = Obstacles(static, placement, after, copper, rules)
    guards: list[Guard] = []
    part_spokes: dict[int, int] = {}
    old = len(tracks)
    for cand in tombstone._candidates(static, tomb):  # pyright: ignore[reportPrivateUsage]
        fp = static.footprints[cand.row]
        pair = [PadRef(cand.row, i) for i in cand.pads]
        sides = [joins.get((cand.row, fp.pads[r.pad].number)) for r in pair]
        if not any(s is not None and s.join in (THERMAL, SOLID) for s in sides):
            continue
        contact: list[int] = []
        for r, s in zip(pair, sides, strict=True):
            traced = copper.contact_width(r, delta)
            if s is not None and s.join == THERMAL:
                traced = max(traced, SPOKES * (s.spoke_width or 0))
            elif s is not None and s.join == SOLID:
                ring = copper.contact_ring(r, delta)
                traced = sum(idist(a, b) for a, b in zip(ring, [*ring[1:], ring[0]], strict=True))
            contact.append(traced)
        big_i = 0 if contact[0] >= contact[1] else 1
        big, small = contact[big_i], contact[1 - big_i]
        if small <= 0:
            continue  # an open pad: ROUTE-OPEN and the DRC report it
        ratio = Fraction(big, max(small, floor))
        limit = Fraction(str(tomb.limit_for("max_ratio", tombstone.PARAMS, (part_key(fp),)).value))
        target = limit * TARGET
        ppm = div_round(ratio.numerator * 1_000_000, ratio.denominator)
        if ratio <= target:
            guards.append(Guard(fp.ref, ppm, "none"))
            continue
        side, other = sides[big_i], sides[1 - big_i]
        thin_is_trace = other is None or other.join == TRACE
        if side is None or side.join == TRACE or not thin_is_trace:
            guards.append(Guard(fp.ref, ppm, "unresolved"))
            continue
        thin = pair[1 - big_i]
        pad = fp.pads[thin.pad]
        need = Fraction(big) / target
        width = -(-need.numerator // (need.denominator * STEP_NM)) * STEP_NM
        if width <= min(pad.size):
            gap = max((z.thermal_gap for z in out_zones if z.net == side.net), default=0)
            found = _widened(
                static, obs, copper, tracks, thin, width, max(pad.size) // 2 + gap + WIDEN_EXTRA_NM
            )
            if found is not None:
                gone, pieces = found
                tracks = [t for i, t in enumerate(tracks) if i not in gone] + pieces
                for t in pieces:
                    obs.add_track(t)
                guards.append(Guard(fp.ref, ppm, "widen", width))
                continue
        if side.join == THERMAL:
            spoke = int(target * max(small, floor) / SPOKES) // STEP_NM * STEP_NM
            if spoke >= max(rules.min_width, STEP_NM) and spoke < (side.spoke_width or 0):
                part_spokes[cand.row] = spoke
                for key, j in list(joins.items()):
                    if key[0] == cand.row and j.join == THERMAL:
                        joins[key] = replace(j, spoke_width=spoke)
                guards.append(Guard(fp.ref, ppm, "spokes", spoke))
                continue
        guards.append(Guard(fp.ref, ppm, "unresolved"))
    if len(tracks) != old:
        tracks.sort(key=lambda t: (t.net or "", t.layer, t.start, t.end, t.width))

    # ------------------------------------------------------------ rules

    lines: list[str] = []
    zone_spoke = {(z.net): z.thermal_bridge for z in out_zones}
    for (row, number), j in sorted(joins.items(), key=lambda kv: (kv[1].pad, kv[1].path)):
        fp = static.footprints[row]
        if _UNSAFE.intersection(fp.ref + number):
            notes.append(f"{j.pad}: the name cannot be written in a design rule, so no rule is written")
            continue
        cond = f"A.Reference == '{fp.ref}' && A.Pad_Number == '{number}'"
        if (row, number) in none_pads:
            lines.append(_rule(f"copperlint:join:{j.pad}", "zone_connection none", cond))
        elif j.join == SOLID:
            lines.append(_rule(f"copperlint:join:{j.pad}", "zone_connection solid", cond))
        elif j.join == THERMAL and row not in part_spokes and j.spoke_width != zone_spoke.get(j.net):
            width = f"thermal_spoke_width (min {_mm_text(j.spoke_width or 0)})"
            lines.append(_rule(f"copperlint:join:{j.pad}", width, cond))
    for row, spoke in sorted(part_spokes.items(), key=lambda kv: static.footprints[kv[0]].ref):
        ref_name = static.footprints[row].ref
        if _UNSAFE.intersection(ref_name):
            continue
        lines.append(
            _rule(
                f"copperlint:spoke:{ref_name}",
                f"thermal_spoke_width (min {_mm_text(spoke)})",
                f"A.Reference == '{ref_name}'",
            )
        )
    if lines:
        lines.append(_rule("copperlint:spokes", "min_resolved_spokes 2"))
    return JoinPlan(
        tuple(sorted(joins.values(), key=lambda j: (j.net, j.pad, j.path))),
        tuple(sorted(guards, key=lambda g: g.ref)),
        tuple(out_zones),
        tuple(tracks),
        "".join(f"{line}\n" for line in lines),
        tuple(dict.fromkeys(notes)),
    )


# --------------------------------------------------------------------------- starved pads


def starved_pads(
    model: CopperModel, report: Mapping[str, Any], origin: tuple[int, int], nets: Collection[str]
) -> list[PadRef]:
    """Pads of ``nets`` that the DRC report names in a ``starved_thermal`` finding (by item position)."""
    found: dict[PadRef, None] = {}
    ox, oy = origin
    for raw in _list(report.get("violations")):
        v = _map(raw)
        if v.get("type") != "starved_thermal":
            continue
        for it in _list(v.get("items")):
            pos = _map(_map(it).get("pos"))
            if "x" not in pos or "y" not in pos:
                continue
            at = (mm_to_nm(float(pos["x"])) - ox, mm_to_nm(float(pos["y"])) - oy)
            for net in sorted(nets):
                for ref in model.net_pads(net):
                    if point_in(at, model.pad(ref).polygon) >= 0:
                        found.setdefault(ref)
    return sorted(found, key=lambda r: (r.fp, r.pad))


def starved_tracks(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    rules: WireRules,
    pads: Sequence[PadRef],
) -> tuple[list[Track], list[str]]:
    """A track join for each starved pad: the nearest same-net pad, via or track end that an exact-checked
    straight or L-shaped track reaches on a layer of the pad. Returns the tracks and, for each pad no
    track reaches, its name. ``routing`` is the refilled copy's copper; deterministic (ties by position)."""
    model = CopperModel(static, placement, routing)
    obs = Obstacles(static, placement, routing, model, rules)
    tracks: list[Track] = []
    left: list[str] = []
    for ref in pads:
        fp = static.footprints[ref.fp]
        name = f"{fp.ref}.{fp.pads[ref.pad].number}"
        net = fp.pads[ref.pad].net
        if net is None:
            left.append(name)
            continue
        pad = model.pad(ref)
        start = model.pad_point(ref)[:2]
        width = max(rules.for_net(net).width, rules.min_width)
        own = set(model.net_pads(net))
        done = False
        for li in sorted(pad.layers):
            layer = model.layers[li]
            targets: set[tuple[int, int]] = set()
            for other in own - {ref}:
                if li in model.pad(other).layers:
                    targets.add(model.pad_point(other)[:2])
            targets.update(t.start for t in routing.tracks if t.net == net and t.layer == layer)
            targets.update(t.end for t in routing.tracks if t.net == net and t.layer == layer)
            targets.update(v.at for v in routing.vias if v.net == net and li in model.via_span(v))
            near = sorted((idist(start, t), t) for t in targets if t != start)[:STARVED_TARGETS]
            for _, goal in near:
                for _, pts in _candidates(start, goal):
                    if obs.blocker(li, pts, width, net, own, own_net_holes=True) is None:
                        for a, b in zip(pts, pts[1:], strict=False):
                            t = _new_track(Track(a, b, width, layer, net, None), a, b, width, static.origin)
                            tracks.append(t)
                            obs.add_track(t)
                        done = True
                        break
                if done:
                    break
            if done:
                break
        if not done:
            left.append(name)
    return tracks, left


VIA_RINGS: Final = tuple(range(300_000, 3_000_001, 150_000))
"""Heuristic: distances from the pad centre at which a join via is tried, nearest first."""
_DIRS: Final = ((1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (-1, -1), (1, -1))


def via_joins(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    rules: WireRules,
    pads: Sequence[PadRef],
    sizes: Mapping[str, tuple[int, int]],
) -> tuple[list[Track], list[Via], list[str]]:
    """For each pad a pour left apart: the nearest through via that the exact check accepts, and a short
    exact-checked track from the pad to it. The pour on the other layer then picks the via up. Returns the
    tracks, the vias and the names of pads that no via position serves. ``sizes`` is net to (via, drill)."""
    model = CopperModel(static, placement, routing)
    obs = Obstacles(static, placement, routing, model, rules)
    copper = static.stackup.copper_layers
    all_layers = tuple(range(len(model.layers)))
    tracks: list[Track] = []
    vias: list[Via] = []
    left: list[str] = []
    for ref in pads:
        fp = static.footprints[ref.fp]
        name = f"{fp.ref}.{fp.pads[ref.pad].number}"
        net = fp.pads[ref.pad].net
        if net is None or net not in sizes or not copper:
            left.append(name)
            continue
        size, drill = sizes[net]
        c = model.pad_point(ref)[:2]
        width = max(rules.for_net(net).width, rules.min_width)
        own = set(model.net_pads(net))
        done = False
        for li in sorted(model.pad(ref).layers):
            for r in VIA_RINGS:
                for ux, uy in _DIRS:
                    k = r if ux == 0 or uy == 0 else div_round(r * 7071, 10_000)
                    at = (c[0] + ux * k, c[1] + uy * k)
                    if obs.via_blocker(at, size, drill, all_layers, net) is not None:
                        continue
                    way = next(
                        (
                            pts
                            for _, pts in _candidates(c, at)
                            if obs.blocker(li, pts, width, net, own, own_net_holes=True) is None
                        ),
                        None,
                    )
                    if way is None:
                        continue
                    ox, oy = static.origin
                    uid = str(uuid.uuid5(NS_ROUTE, f"via|{net}|{at[0] + ox},{at[1] + oy}|{size}|{drill}"))
                    via = Via(at, size, drill, (copper[0], copper[-1]), net=net, uuid=uid)
                    obs.add_via(via)
                    vias.append(via)
                    for a, b in zip(way, way[1:], strict=False):
                        t = _new_track(
                            Track(a, b, width, model.layers[li], net, None), a, b, width, static.origin
                        )
                        obs.add_track(t)
                        tracks.append(t)
                    done = True
                    break
                if done:
                    break
            if done:
                break
        if not done:
            left.append(name)
    return tracks, vias, left
