"""Part classes the HARD rules treat differently: mechanical markers and edge-mounted parts.

Roles come from the derived facts (``ctx.facts``); a footprint the facts do not list has no role, and
nothing is guessed from its name here except the unnamed ``REF**`` placeholder.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Footprint, PadKind
from copperlint.rules.builtin._courtyard import Piece, ShapeCache

MECHANICAL_ROLES = frozenset({"mechanical"})
EDGE_ROLES = frozenset({"mechanical", "connector"})
"""Roles whose courtyard is meant to reach the board edge (plugs, switches, mounting holes)."""


def fact_roles(facts: Mapping[str, Any]) -> dict[str, str]:
    """Footprint key to role, as far as the facts list it."""
    out: dict[str, str] = {}
    for c in facts.get("components", ()):
        if isinstance(c, Mapping) and "id" in c and "role" in c:
            out[str(c["id"])] = str(c["role"])  # pyright: ignore[reportUnknownArgumentType]
    return out


def has_nets(static: BoardStatic) -> bool:
    return any(p.net is not None for fp in static.footprints for p in fp.pads)


def is_marker(fp: Footprint, role: str | None, board_has_nets: bool) -> bool:
    """A mechanical part, fiducial, logo or unnamed placeholder: no copper of its own on any net.

    The no-net test applies only when the board has nets at all (a board without a netlist says nothing
    about which parts are electrical).
    """
    if fp.ref.startswith("REF**") or role in MECHANICAL_ROLES:
        return True
    return board_has_nets and all(p.net is None for p in fp.pads)


def _squashed(name: str) -> str:
    return name.replace("_", "").replace("-", "").casefold()


def is_mounting_hole(fp: Footprint) -> bool:
    """A mounting hole: the footprint or library name starts with ``MountingHole`` (case, ``_`` and ``-``
    ignored), or a board-only footprint whose pads are all non-plated holes. Its courtyard is the clearance
    of the screw head, washer or standoff."""
    lib, _, name = fp.lib_id.rpartition(":")
    if any(_squashed(s).startswith("mountinghole") for s in (lib, name)):
        return True
    return "board_only" in fp.attributes and bool(fp.pads) and all(p.kind is PadKind.NPTH for p in fp.pads)


def is_courtyard_detached(fp: Footprint) -> bool:
    """No courtyard of ``fp`` contains any of its pad or hole centres (a courtyard left at the footprint
    origin while the hole is elsewhere), so the courtyard says nothing about where the clearance is."""
    polys = (*fp.courtyard_mount, *fp.courtyard_opposite)
    return bool(polys and fp.pads) and all(point_in(p.at, poly) < 0 for p in fp.pads for poly in polys)


def is_overlap_exempt(fp: Footprint, role: str | None, board_has_nets: bool) -> bool:
    """A marker the courtyard overlap test leaves out: any marker but a mounting hole whose courtyard is
    around its hole."""
    return is_marker(fp, role, board_has_nets) and (not is_mounting_hole(fp) or is_courtyard_detached(fp))


def copperless_pieces(
    cache: ShapeCache, row: int, x: int, y: int, rot: int, side: int
) -> tuple[str, tuple[Piece, ...]]:
    """What stands for a footprint without copper on the board: ``("hole", boxes of its non-plated holes)``,
    else ``("body", its mount-side courtyard)`` (empty when it has neither)."""
    fp = cache.static.footprints[row]
    holes = tuple(
        pc
        for pad, (_, pc) in zip(fp.pads, cache.pads(row, x, y, rot, side), strict=True)
        if pad.kind is PadKind.NPTH
    )
    if holes:
        return "hole", holes
    return "body", cache.place(row, x, y, rot, side).side(side)


def copper_pieces(cache: ShapeCache, row: int, x: int, y: int, rot: int, side: int) -> tuple[Piece, ...]:
    """Outlines of the pads that carry copper (not the non-plated holes) of ``row`` placed at the pose."""
    fp = cache.static.footprints[row]
    return tuple(
        pc
        for pad, (sides, pc) in zip(fp.pads, cache.pad_outlines(row, x, y, rot, side), strict=True)
        if sides and pad.kind is not PadKind.NPTH
    )
