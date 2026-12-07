"""Corpus statistics: how human engineers placed parts on public boards.

Every statistic is measured on a board read by ``io.kicad_file.reader`` and returned as a list of
millimetre values (or one number per board). Pooled percentiles over many boards are the evidence
for rule thresholds.

The part roles and net kinds used here come from ``heuristic_roles``, the single switch point: it
returns the facts extractor's view (``facts_roles``); ``name_based_roles`` is the earlier name-only
guess, kept for comparison. Only the return value (``Roles``) is read by the measurements.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

import numpy as np
from numpy.typing import NDArray

from copperlint.core.geometry import (
    courtyards_on_board,
    gap_pairs,
    outside_distance,
    pad_center_on_board,
)
from copperlint.core.model import BoardStatic, Footprint, Placement, Polygon, Side

MM = 1_000_000
PERCENTILES = (5, 15, 50, 85, 95)
"""Reported percentiles (plus min and max)."""
NEAR_DECAP_MM = 6
"""Caps farther than this from every supply pin are probably not decoupling that pin (rail or bulk caps)."""
EDGE_BAND_MM = 3
"""Parts closer to the edge than this form the edge population."""
GAP_REACH_MM = 5
"""Neighbour courtyards farther apart than this are not paired."""
SMALL_CAP_F = 100e-9
DECAP_MAX_F = 1e-6


# --------------------------------------------------------------------------- roles (replaceable)


@dataclass(frozen=True)
class Roles:
    """What the measurements need to know about a board; produced by ``heuristic_roles``."""

    part_role: Mapping[str, str]
    """Footprint key -> ``ic`` / ``crystal`` / ``cap`` / ``polarised_cap`` / ``mechanical`` / ``other``."""
    cap_farad: Mapping[str, float]
    """Footprint key -> capacitance in farad where the value parsed."""
    net_kind: Mapping[str, str]
    """Net name -> ``ground`` / ``power`` / ``signal``."""
    assembled: frozenset[str] = field(default_factory=frozenset[str])
    """Keys of parts that are placed (not DNP, not board-only, not purely mechanical)."""


_GROUND_RE = re.compile(r"^(A|D|P|S|C|E|SIG|PWR)?GND\w*$|^VSS\w*$|^0V$|^(EARTH|CHASSIS|PE)$|GND$", re.I)
_POWER_RE = re.compile(
    r"^\+|^-?\d+V\d*|^V(CC|DD|EE|BAT|BUS|IN|SYS|IO|REF|USB)\w*|^VDD\w*|V\d+$|^\w*_\d+V\d*$", re.I
)
_VALUE_RE = re.compile(r"^(\d+)(?:[.,](\d+))?\s*([pnuµμm])(\d*)\s*F?", re.I)
_LEADING_UNIT_RE = re.compile(r"^([pnuµμm])(\d+)F?$", re.I)
_CAP_UNITS = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3}
_POLARISED_RE = re.compile(r"CP_|Tantalum|Elec|Polymer", re.I)
_CRYSTAL_RE = re.compile(r"Crystal|XTAL|Resonator", re.I)
_SUPPLY_PIN_RE = re.compile(r"^(A|D)?V(DD|CC)\w*|^VBAT|^VIN\w*|^VREF\w*|^VDDIO\w*|^V\+$", re.I)
_PREFIX_RE = re.compile(r"^[A-Za-z]+")


def parse_capacitance(value: str) -> float | None:
    """``100n`` -> 1e-7, ``4u7`` -> 4.7e-6, ``0.1uF`` -> 1e-7, ``u1`` -> 1e-7 (a leading unit letter means
    0.x); None without a unit letter (p n u m)."""
    parts = value.split()
    if not parts:
        return None
    lead = _LEADING_UNIT_RE.match(parts[0])
    if lead is not None:
        return float(Decimal("0." + lead.group(2))) * _CAP_UNITS[lead.group(1).lower()]
    m = _VALUE_RE.match(parts[0])
    if m is None:
        return None
    whole, frac1, unit, frac2 = m.groups()
    digits = frac1 or frac2 or ""
    return float(Decimal(whole + ("." + digits if digits else ""))) * _CAP_UNITS[unit.lower()]


def _prefix(ref: str) -> str:
    m = _PREFIX_RE.match(ref)
    return m.group(0).upper() if m else ""


def net_kind_of(name: str, pads_pintypes: Iterable[str | None]) -> str:
    bare = name.rsplit("/", 1)[-1]
    if _GROUND_RE.search(bare):
        return "ground"
    if any(t == "power_out" for t in pads_pintypes) or _POWER_RE.search(bare):
        return "power"
    return "signal"


def heuristic_roles(static: BoardStatic) -> Roles:
    """The roles the measurements use: the facts extractor's (switch here to change them)."""
    return facts_roles(static)


def facts_roles(static: BoardStatic) -> Roles:
    """Roles from the facts extractor: net kinds, ic / crystal / mechanical parts, and which two-pad
    parts are non-polarised or polarised capacitors (the facts only say ``passive``, so the capacitor
    shape test of ``name_based_roles`` is kept, plus every part the extractor lists as a decap candidate).
    Heights are not read here (no 3D models), so facts heights stay empty."""
    from copperlint.intent.facts import extract_facts
    from copperlint.io.component_loader import ComponentKnowledge

    ck = ComponentKnowledge(read_heights=False)
    facts = extract_facts(static, None, None, {fp.key: ck.describe(fp) for fp in static.footprints})
    net_kind = {str(n["name"]): str(n["kind"]) for n in facts["nets"]}
    for n in static.nets:
        net_kind.setdefault(n.name, "signal")
    fact_role = {str(c["id"]): str(c["role"]) for c in facts["components"]}
    decap_ids = {str(d["component"]["id"]) for d in facts["decap_candidates"]}
    part_role: dict[str, str] = {}
    cap_f: dict[str, float] = {}
    assembled: set[str] = set()
    for fp in static.footprints:
        shape = _part_role(fp)
        fr = fact_role.get(fp.key, "other")
        if fr == "mechanical" or fr == "test_point" or shape == "mechanical":
            role = "mechanical"
        elif fr == "crystal":
            role = "crystal"
        elif fr == "ic":
            role = "ic"
        elif shape in ("cap", "polarised_cap"):
            role = shape
        elif fp.key in decap_ids:
            role = "cap"
        else:
            role = "other"
        part_role[fp.key] = role
        if role in ("cap", "polarised_cap"):
            f = parse_capacitance(fp.field("Value") or "")
            if f is not None:
                cap_f[fp.key] = f
        if role != "mechanical" and not ({"dnp", "board_only"} & set(fp.attributes)):
            assembled.add(fp.key)
    return Roles(part_role, cap_f, net_kind, frozenset(assembled))


def name_based_roles(static: BoardStatic) -> Roles:
    """Roles from names and pad types only (the first version of ``heuristic_roles``)."""
    pintypes: dict[str, list[str | None]] = {}
    for fp in static.footprints:
        for pad in fp.pads:
            if pad.net:
                pintypes.setdefault(pad.net, []).append(pad.pintype)
    net_kind = {n.name: net_kind_of(n.name, pintypes.get(n.name, ())) for n in static.nets}
    part_role: dict[str, str] = {}
    cap_f: dict[str, float] = {}
    assembled: set[str] = set()
    for fp in static.footprints:
        role = _part_role(fp)
        part_role[fp.key] = role
        if role in ("cap", "polarised_cap"):
            f = parse_capacitance(fp.field("Value") or "")
            if f is not None:
                cap_f[fp.key] = f
        if role != "mechanical" and not ({"dnp", "board_only"} & set(fp.attributes)):
            assembled.add(fp.key)
    return Roles(part_role, cap_f, net_kind, frozenset(assembled))


def _part_role(fp: Footprint) -> str:
    lib, _, name = fp.lib_id.rpartition(":")
    netted = [p for p in fp.pads if p.net]
    numbered = [p for p in fp.pads if p.number]
    prefix = _prefix(fp.ref)
    if "board_only" in fp.attributes or not numbered or re.match(r"MountingHole|Fiducial", lib + name):
        return "mechanical"
    if lib == "TestPoint" or prefix == "TP":
        return "mechanical"
    has_power_in = any(p.pintype == "power_in" for p in fp.pads)
    if (_CRYSTAL_RE.search(lib + ":" + name) or prefix in ("Y", "XTAL")) and 2 <= len(fp.pads) <= 4:
        return "ic" if has_power_in else "crystal"
    if lib.startswith("Connector") or prefix in ("J", "P", "CN"):
        return "other"
    if (prefix == "C" or lib.startswith("Capacitor")) and len(netted) == 2 and len(fp.pads) == 2:
        return "polarised_cap" if _POLARISED_RE.search(lib + ":" + name) else "cap"
    if prefix in ("U", "IC") or (has_power_in and len(netted) >= 3):
        return "ic"
    return "other"


# --------------------------------------------------------------------------- measurement helpers


@dataclass(frozen=True)
class _Pad:
    key: str
    ref: str
    side: int
    at: tuple[int, int]
    net: str
    pintype: str | None
    pinfunction: str | None


def _pads(static: BoardStatic, placement: Placement) -> list[_Pad]:
    out: list[_Pad] = []
    for i, fp in enumerate(static.footprints):
        x, y = int(placement.x[i]), int(placement.y[i])
        rot, side = int(placement.rot[i]), int(placement.side[i])
        for pad in fp.pads:
            if pad.net:
                at = pad_center_on_board(pad, x, y, rot, side)
                out.append(_Pad(fp.key, fp.ref, side, at, pad.net, pad.pintype, pad.pinfunction))
    return out


def _d_mm(a: tuple[int, int], b: tuple[int, int]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1]) / MM


def _add(out: dict[str, list[float]], key: str, v: float) -> None:
    out.setdefault(key, []).append(v)


def _tag(a_side: int, b_side: int) -> str:
    return "same" if a_side == b_side else "opp"


def _by_net(pads: Sequence[_Pad]) -> dict[str, list[_Pad]]:
    d: dict[str, list[_Pad]] = {}
    for p in pads:
        d.setdefault(p.net, []).append(p)
    return d


def _two_pad_cap_nets(fp: Footprint) -> tuple[str, str] | None:
    nets = [p.net for p in fp.pads if p.net]
    return (nets[0], nets[1]) if len(nets) == 2 and nets[0] != nets[1] else None


# --------------------------------------------------------------------------- statistics


def decap_distances(
    static: BoardStatic, placement: Placement, roles: Roles, pads: Sequence[_Pad] | None = None
) -> dict[str, list[float]]:
    """Decap pad -> nearest power pin of an IC on the same supply net, pad centre to pad centre.

    Keys: ``decap_pin.{same,opp}.{le100n,gt100n}`` (planar, mm) and
    ``decap_pin_through.opp.{le100n,gt100n}`` (through the board thickness). A decap is a
    non-polarised two-pad capacitor of at most 1 uF between a ground net and a power net.
    """
    pads = pads if pads is not None else _pads(static, placement)
    by_key = {p.key: [] for p in pads}
    for p in pads:
        by_key[p.key].append(p)
    ic_pins = _by_net([p for p in pads if roles.part_role.get(p.key) == "ic" and _is_supply_pin(p)])
    t = static.stackup.board_thickness / MM
    out: dict[str, list[float]] = {}
    for fp in static.footprints:
        f = roles.cap_farad.get(fp.key)
        if roles.part_role[fp.key] != "cap" or f is None or f > DECAP_MAX_F or fp.key not in roles.assembled:
            continue
        nets = _two_pad_cap_nets(fp)
        if nets is None:
            continue
        kinds = {roles.net_kind.get(n) for n in nets}
        if kinds != {"ground", "power"}:
            continue
        supply = nets[0] if roles.net_kind[nets[0]] == "power" else nets[1]
        pins = ic_pins.get(supply)
        mine = [p for p in by_key[fp.key] if p.net == supply]
        if not pins or not mine:
            continue
        cap = mine[0]
        best = min(pins, key=lambda q: (_d_mm(cap.at, q.at), q.key, q.at))
        d = _d_mm(cap.at, best.at)
        size = "le100n" if f <= SMALL_CAP_F * 1.0001 else "gt100n"
        tag = _tag(cap.side, best.side)
        _add(out, f"decap_pin.{tag}.{size}", d)
        if tag == "same" and d <= NEAR_DECAP_MM:
            _add(out, f"decap_pin_near.same.{size}", d)
        if tag == "opp":
            _add(out, f"decap_pin_through.opp.{size}", math.hypot(d, t))
    return out


def _is_supply_pin(p: _Pad) -> bool:
    if p.pintype is not None:
        return p.pintype == "power_in"
    if p.pinfunction is None:
        return True  # no pin data in the file: every IC pad on a supply net counts
    return bool(_SUPPLY_PIN_RE.search(p.pinfunction))


def crystal_distances(
    static: BoardStatic, placement: Placement, roles: Roles, pads: Sequence[_Pad] | None = None
) -> dict[str, list[float]]:
    """Crystal pad -> nearest IC pad on the same net (``xtal_clock.{same,opp}``) and load capacitor
    -> crystal pad on the shared net (``load_cap_xtal.{same,opp}``; capacitors of at most 100 nF
    between a crystal net and ground)."""
    pads = pads if pads is not None else _pads(static, placement)
    nets = _by_net(pads)
    out: dict[str, list[float]] = {}
    xtal_pads: dict[str, list[_Pad]] = {}
    for p in pads:
        if roles.part_role.get(p.key) == "crystal" and roles.net_kind.get(p.net) != "ground":
            xtal_pads.setdefault(p.net, []).append(p)
            ics = [q for q in nets[p.net] if roles.part_role.get(q.key) == "ic"]
            if ics:
                q = min(ics, key=lambda q: (_d_mm(p.at, q.at), q.key, q.at))
                _add(out, f"xtal_clock.{_tag(p.side, q.side)}", _d_mm(p.at, q.at))
    for fp in static.footprints:
        f = roles.cap_farad.get(fp.key)
        if roles.part_role[fp.key] != "cap" or f is None or f > SMALL_CAP_F * 1.0001:
            continue
        pair = _two_pad_cap_nets(fp)
        if pair is None or fp.key not in roles.assembled:
            continue
        for n in pair:
            other = pair[1] if n == pair[0] else pair[0]
            if n in xtal_pads and roles.net_kind.get(other) == "ground":
                cap = next(p for p in nets[n] if p.key == fp.key)
                x = min(xtal_pads[n], key=lambda q: (_d_mm(cap.at, q.at), q.key, q.at))
                _add(out, f"load_cap_xtal.{_tag(cap.side, x.side)}", _d_mm(cap.at, x.at))
    return out


def neighbour_gaps(
    static: BoardStatic, placement: Placement, roles: Roles, heights_mm: Mapping[str, float] | None = None
) -> dict[str, list[float]]:
    """Gaps between mount-side courtyards of same-side neighbours within ``GAP_REACH_MM``.

    Keys: ``courtyard_gap`` (all pairs, mm, 0 where they touch or overlap) and, for pairs whose two
    heights are known: ``height_diff`` (mm, every such pair), ``gap_dh_ge1`` (gap of pairs with a
    height difference of at least 1 mm) and ``gap_per_dh`` (gap divided by that difference).
    """
    heights = heights_mm or {}
    polys: list[Polygon] = []
    owner: list[int] = []
    for i, fp in enumerate(static.footprints):
        if fp.key not in roles.assembled:
            continue
        top, bottom = courtyards_on_board(static, placement, i)
        mount = bottom if int(placement.side[i]) == int(Side.BOTTOM) else top
        for poly in mount:
            polys.append(poly)
            owner.append(i)
    best: dict[tuple[int, int], int] = {}
    for a, b, g in gap_pairs(polys, GAP_REACH_MM * MM):
        i, j = owner[a], owner[b]
        if i == j or int(placement.side[i]) != int(placement.side[j]):
            continue
        k = (i, j) if i < j else (j, i)
        if g < best.get(k, 1 << 62):
            best[k] = g
    out: dict[str, list[float]] = {}
    for (i, j), g in sorted(best.items()):
        gap = g / MM
        _add(out, "courtyard_gap", gap)
        hi, hj = heights.get(static.footprints[i].key), heights.get(static.footprints[j].key)
        if hi is not None and hj is not None:
            dh = abs(hi - hj)
            _add(out, "height_diff", dh)
            if dh >= 1.0:
                _add(out, "gap_dh_ge1", gap)
                _add(out, "gap_per_dh", gap / dh)
    return out


def _seg_min_dist(pts: NDArray[np.float64], a: NDArray[np.float64], b: NDArray[np.float64]) -> float:
    """Smallest distance from any point of ``pts`` (n, 2) to any segment a[k]-b[k]."""
    ab = b - a
    ab2 = np.maximum((ab * ab).sum(axis=1), 1e-12)
    ap = pts[:, None, :] - a[None, :, :]
    t = np.clip((ap * ab[None, :, :]).sum(axis=2) / ab2[None, :], 0.0, 1.0)
    proj = a[None, :, :] + t[:, :, None] * ab[None, :, :]
    d = np.sqrt(((pts[:, None, :] - proj) ** 2).sum(axis=2))
    return float(d.min())


def _segments(poly: Polygon) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    p = poly.pts.astype(np.float64)
    return p, np.roll(p, -1, axis=0)


def edge_insets(static: BoardStatic, placement: Placement, roles: Roles) -> dict[str, list[float]]:
    """Distance from each assembled part's courtyard to the nearest outline edge, for parts fully
    inside the outline. Keys: ``courtyard_inset`` (mm), ``courtyard_inset_edge`` (the same for parts within
    ``EDGE_BAND_MM`` of the edge) and ``outline_outside_count`` (one number: parts not fully inside)."""
    outline = placement.outline
    rings = [outline.outer, *outline.holes]
    o_a, o_b = zip(*(_segments(r) for r in rings), strict=True)
    oa, ob = np.concatenate(o_a), np.concatenate(o_b)
    out: dict[str, list[float]] = {}
    outside = 0
    for i, fp in enumerate(static.footprints):
        if fp.key not in roles.assembled:
            continue
        top, bottom = courtyards_on_board(static, placement, i)
        polys = [*top, *bottom]
        if not polys:
            continue
        if any(outside_distance(p, outline) > 0 for p in polys):
            outside += 1
            continue
        best = math.inf
        for poly in polys:
            pts, nxt = _segments(poly)
            d1 = _seg_min_dist(pts, oa, ob)
            lo, hi = pts.min(axis=0) - d1, pts.max(axis=0) + d1
            near = oa[((oa >= lo) & (oa <= hi)).all(axis=1)]
            d2 = _seg_min_dist(near, pts, nxt) if len(near) else math.inf
            best = min(best, d1, d2)
        _add(out, "courtyard_inset", best / MM)
        if best / MM <= EDGE_BAND_MM:
            _add(out, "courtyard_inset_edge", best / MM)
    out["outline_outside_count"] = [float(outside)]
    return out


def board_scalars(static: BoardStatic, placement: Placement, roles: Roles) -> dict[str, float]:
    """``bottom_frac`` (share of assembled parts on the bottom), ``parts_per_cm2`` (assembled parts
    per cm2 of outline area), ``n_parts``, ``area_cm2``."""
    sides = [int(placement.side[i]) for i, fp in enumerate(static.footprints) if fp.key in roles.assembled]
    n = len(sides)
    area_nm2 = abs(_area2(placement.outline.outer)) / 2 - sum(
        abs(_area2(h)) / 2 for h in placement.outline.holes
    )
    area_cm2 = area_nm2 / 1e14
    return {
        "bottom_frac": (sum(sides) / n) if n else 0.0,
        "parts_per_cm2": (n / area_cm2) if area_cm2 > 0 else 0.0,
        "n_parts": float(n),
        "area_cm2": area_cm2,
    }


def _area2(poly: Polygon) -> float:
    x, y = poly.pts[:, 0].astype(np.float64), poly.pts[:, 1].astype(np.float64)
    return float((x * np.roll(y, -1) - np.roll(x, -1) * y).sum())


def measure_board(
    static: BoardStatic,
    placement: Placement,
    *,
    roles_fn: Callable[[BoardStatic], Roles] = heuristic_roles,
    heights_mm: Mapping[str, float] | None = None,
) -> tuple[dict[str, list[float]], dict[str, float]]:
    """All lists of one board and its scalars."""
    roles = roles_fn(static)
    pads = _pads(static, placement)
    lists: dict[str, list[float]] = {}
    for part in (
        decap_distances(static, placement, roles, pads),
        crystal_distances(static, placement, roles, pads),
        neighbour_gaps(static, placement, roles, heights_mm),
        edge_insets(static, placement, roles),
    ):
        lists.update(part)
    return lists, board_scalars(static, placement, roles)


# --------------------------------------------------------------------------- pooling


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile of an ascending list."""
    if not sorted_values:
        raise ValueError("no values")
    pos = (len(sorted_values) - 1) * q / 100
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def summarise(values: Iterable[float]) -> dict[str, float | int]:
    v = sorted(values)
    if not v:
        return {"n": 0}
    row: dict[str, float | int] = {"n": len(v), "min": v[0]}
    for q in PERCENTILES:
        row[f"p{q}"] = percentile(v, q)
    row["max"] = v[-1]
    return row


def pool(
    per_board: Mapping[str, Mapping[str, Sequence[float]]], boards: Iterable[str] | None = None
) -> dict[str, dict[str, float | int]]:
    """Pooled summary of every list statistic over ``boards`` (default all)."""
    names = sorted(per_board) if boards is None else sorted(boards)
    keys = sorted({k for b in names for k in per_board[b]})
    out: dict[str, dict[str, float | int]] = {}
    for k in keys:
        row = summarise(x for b in names for x in per_board[b].get(k, ()))
        row["boards"] = sum(1 for b in names if per_board[b].get(k))
        out[k] = row
    return out


def pool_scalars(
    scalars: Mapping[str, Mapping[str, float]], boards: Iterable[str] | None = None
) -> dict[str, dict[str, float | int]]:
    """Distribution across boards of each per-board scalar."""
    names = sorted(scalars) if boards is None else sorted(boards)
    keys = sorted({k for b in names for k in scalars[b]})
    out: dict[str, dict[str, float | int]] = {}
    for k in keys:
        row = summarise(scalars[b][k] for b in names if k in scalars[b])
        row["boards"] = row["n"]
        out[k] = row
    return out


# --------------------------------------------------------------------------- report


TITLES: Mapping[str, str] = {
    "decap_pin.same.le100n": "decap <= 100 nF to nearest supply pin, same side (mm)",
    "decap_pin.same.gt100n": "decap > 100 nF (<= 1 uF) to nearest supply pin, same side (mm)",
    "decap_pin_near.same.le100n": "decap <= 100 nF, same side, only caps within 6 mm of a supply pin (mm)",
    "decap_pin_near.same.gt100n": "decap > 100 nF, same side, only caps within 6 mm of a supply pin (mm)",
    "decap_pin.opp.le100n": "decap <= 100 nF to nearest supply pin, opposite side, planar (mm)",
    "decap_pin.opp.gt100n": "decap > 100 nF (<= 1 uF) to nearest supply pin, opposite side, planar (mm)",
    "decap_pin_through.opp.le100n": "decap <= 100 nF, opposite side, through the board (mm)",
    "decap_pin_through.opp.gt100n": "decap > 100 nF, opposite side, through the board (mm)",
    "xtal_clock.same": "crystal pad to nearest IC pad on its net, same side (mm)",
    "xtal_clock.opp": "crystal pad to nearest IC pad on its net, opposite side (mm)",
    "load_cap_xtal.same": "crystal load cap to crystal pad, same side (mm)",
    "load_cap_xtal.opp": "crystal load cap to crystal pad, opposite side (mm)",
    "courtyard_gap": "courtyard gap to same-side neighbours within 5 mm (mm)",
    "height_diff": "height difference of neighbour pairs with both heights known (mm)",
    "gap_dh_ge1": "courtyard gap of neighbour pairs with height difference >= 1 mm (mm)",
    "gap_per_dh": "courtyard gap divided by height difference, pairs with difference >= 1 mm",
    "courtyard_inset": "courtyard to outline edge, parts inside the outline (mm)",
    "courtyard_inset_edge": "courtyard to outline edge, parts within 3 mm of the edge (mm)",
    "outline_outside_count": "assembled parts with a courtyard not fully inside the outline (per board)",
    "bottom_frac": "share of assembled parts on the bottom (per board)",
    "parts_per_cm2": "assembled parts per cm2 of board (per board)",
}


def render_markdown(report: Mapping[str, object]) -> str:
    """Markdown tables of the pooled statistics (non-holdout boards and holdout boards)."""
    lines: list[str] = []
    for title, key in (
        ("Pooled, non-holdout boards", "pooled"),
        ("Pooled, holdout boards", "pooled_holdout"),
    ):
        block = report.get(key)
        if not isinstance(block, Mapping):
            continue
        lines += [
            f"### {title}",
            "",
            "| statistic | n | boards | min | p5 | p15 | p50 | p85 | p95 | max |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for name in sorted(block, key=lambda k: (list(TITLES).index(k) if k in TITLES else 99, k)):
            row = block[name]
            assert isinstance(row, Mapping)
            if row["n"] == 0:
                lines.append(f"| {TITLES.get(name, name)} | 0 | 0 | | | | | | | |")
                continue
            cells = " | ".join(f"{row[c]:.3f}" for c in ("min", "p5", "p15", "p50", "p85", "p95", "max"))
            lines.append(f"| {TITLES.get(name, name)} | {row['n']} | {row['boards']} | {cells} |")
        lines.append("")
    boards = report.get("boards")
    if isinstance(boards, Mapping):
        lines += [
            "### Per board",
            "",
            "| board | holdout | parts | cm2 | parts/cm2 | bottom | decap<=100n same p50 (n) "
            "| xtal-clock p50 (n) | gap p50 (n) | inset p50 (n) |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for name in sorted(boards):
            b = boards[name]
            assert isinstance(b, Mapping)
            sc, st = b["scalars"], b["stats"]

            def cell(key: str, st: Mapping[str, Mapping[str, float]] = st) -> str:
                r = st.get(key, {"n": 0})
                return f"{r['p50']:.2f} ({r['n']})" if r["n"] else "-"

            lines.append(
                f"| {name} | {'yes' if b['holdout'] else ''} | {sc['n_parts']:.0f} | {sc['area_cm2']:.1f} | "
                f"{sc['parts_per_cm2']:.1f} | {sc['bottom_frac']:.2f} | {cell('decap_pin.same.le100n')} | "
                f"{cell('xtal_clock.same')} | {cell('courtyard_gap')} | {cell('courtyard_inset')} |"
            )
        lines.append("")
    return "\n".join(lines)


def build_report(
    measured: Mapping[str, tuple[Mapping[str, Sequence[float]], Mapping[str, float]]],
    holdout: Mapping[str, bool],
    skipped: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """JSON-ready report: per-board summaries and pooled percentiles (non-holdout and holdout)."""
    lists = {b: m[0] for b, m in measured.items()}
    scalars = {b: m[1] for b, m in measured.items()}
    train = [b for b in measured if not holdout.get(b, False)]
    held = [b for b in measured if holdout.get(b, False)]
    pooled = pool(lists, train)
    pooled.update(
        pool_scalars({b: {k: scalars[b][k] for k in ("bottom_frac", "parts_per_cm2")} for b in train})
    )
    pooled_h = pool(lists, held)
    pooled_h.update(
        pool_scalars({b: {k: scalars[b][k] for k in ("bottom_frac", "parts_per_cm2")} for b in held})
    )
    boards = {
        b: {
            "holdout": holdout.get(b, False),
            "scalars": dict(scalars[b]),
            "stats": {k: summarise(v) for k, v in sorted(lists[b].items())},
        }
        for b in sorted(measured)
    }
    return {
        "schema": "copperlint/corpus-stats@0",
        "percentile_method": "linear interpolation between closest ranks",
        "boards": boards,
        "pooled": pooled,
        "pooled_holdout": pooled_h,
        "skipped": dict(skipped or {}),
    }
