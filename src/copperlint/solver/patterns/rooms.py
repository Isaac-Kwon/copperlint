"""Rooms generator: a floorplan of one rectangle per block, as proposed ``constraints`` keep-in entries.

It moves nothing. The box around the outline is cut across its longer side into one strip per block, in entry
order, ``gap_mm`` apart. Every strip is wide enough for its widest part, and the rest of the length is shared
in proportion to the blocks' courtyard areas. Current positions are not used.

``room_constraints`` returns the entries; the generator puts each one, as JSON, in a note, so a preview shows
what to send to ``propose_intent``. CON-REGION then checks the rooms once a person has approved them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Outline, Placement
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._courtyard import ShapeCache
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._pattern import part_box
from copperlint.solver.patterns.base import GenOptions, Proposal, register

DEFAULT_GAP_MM: Final = 1.0
"""(heuristic)"""


def _blocks(
    static: BoardStatic, intent: Mapping[str, Any], entry: Mapping[str, Any], notes: list[str]
) -> list[tuple[str, list[tuple[str, int]]]]:
    """``(block id, [(token, row)])`` of every block with a part; group members come from approved groups."""
    resolver = px.Resolver(static, intent)
    groups = {str(g.get("id")): g for g in approved(intent, "groups")}
    seen: set[int] = set()
    out: list[tuple[str, list[tuple[str, int]]]] = []
    for raw in px.as_list(entry.get("blocks")):
        block = px.as_map(raw)
        bid = str(block.get("id", ""))
        tokens = [str(t) for t in px.as_list(block.get("parts"))]
        for gid in px.as_list(block.get("groups")):
            group = groups.get(str(gid))
            if group is None:
                notes.append(f"{bid}: no approved group {gid}")
                continue
            tokens += [str(t) for t in px.as_list(group.get("components"))]
            if "lead" in group:
                tokens.append(str(group["lead"]))
        members: list[tuple[str, int]] = []
        for token in tokens:
            row = resolver.row_of_token(token)
            if row is None:
                notes.append(f"{bid}: {token} names no part")
            elif row not in seen:
                seen.add(row)
                members.append((token, row))
        if members:
            out.append((bid, members))
        else:
            notes.append(f"{bid}: no parts, no room")
    return out


def _on_board(outline: Outline, x: int, y: int) -> bool:
    return point_in((x, y), outline.outer) >= 0 and not any(point_in((x, y), h) > 0 for h in outline.holes)


def room_constraints(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], entry: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], tuple[str, ...]]:
    """One CON-REGION keep-in entry per block (without status and provenance, which the writer sets), and
    notes. No entries when the blocks do not fit on the board."""
    eid = str(entry.get("id", ""))
    notes: list[str] = []
    blocks = _blocks(static, intent, entry, notes)
    if not blocks:
        return [], tuple(notes)
    pts = placement.outline.outer.pts
    lo = (int(pts[:, 0].min()), int(pts[:, 1].min()))
    size = (int(pts[:, 0].max()) - lo[0], int(pts[:, 1].max()) - lo[1])
    along = 0 if size[0] >= size[1] else 1
    across = size[1 - along]
    gap = mm_to_nm(entry.get("gap_mm", DEFAULT_GAP_MM))
    usable = size[along] - gap * (len(blocks) - 1)

    cache = ShapeCache(static)
    widths: list[int] = []
    areas: list[int] = []
    for bid, members in blocks:
        width = area = 0
        for token, row in members:
            box = part_box(cache, row, 0, 0, 0, int(placement.side[row]))
            if box is None:
                continue
            dims = (box[2] - box[0], box[3] - box[1])
            fits = [a for a, b in (dims, dims[::-1]) if b <= across]
            if not fits:
                notes.append(f"{bid}: {token} is wider than the board")
                return [], tuple(notes)
            width = max(width, min(fits))
            area += dims[0] * dims[1]
        widths.append(width)
        areas.append(max(area, 1))
    if sum(widths) > usable or sum(areas) > usable * across:
        notes.append("the blocks do not fit on the board side by side")
        return [], tuple(notes)

    spare = usable - sum(widths)
    lengths = [w + spare * a // sum(areas) for w, a in zip(widths, areas, strict=True)]
    lengths[-1] += usable - sum(lengths)

    ox, oy = static.origin
    out: list[dict[str, Any]] = []
    start = lo[along]
    for (bid, members), length, area in zip(blocks, lengths, areas, strict=True):
        if length * across < area:
            notes.append(f"{bid}: the room is smaller than the courtyards of its parts")
        a = [lo[0], lo[1]]
        b = [lo[0] + size[0], lo[1] + size[1]]
        a[along], b[along] = start, start + length
        corners = [(a[0], a[1]), (b[0], a[1]), (b[0], b[1]), (a[0], b[1])]
        if not all(_on_board(placement.outline, x, y) for x, y in corners):
            notes.append(f"{bid}: the room reaches past the outline")
        out.append(
            {
                "id": f"room-{eid}-{bid}",
                "kind": "CON-REGION",
                "purpose": f"room of block {bid} ({eid})",
                "components": [token for token, _ in members],
                "mode": "keep_in",
                "polygon_mm": [[nm_to_mm(x + ox), nm_to_mm(y + oy)] for x, y in corners],
            }
        )
        start += length + gap
    return out, tuple(notes)


def generate_rooms(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    frozen: Mapping[int, str],
    opts: GenOptions,
) -> Proposal:
    entries, notes = room_constraints(static, placement, intent, entry)
    if entries:
        notes = (
            *notes,
            "rooms move nothing: propose these constraints entries (each needs a citation)",
            *(json.dumps(e, separators=(",", ":"), ensure_ascii=False) for e in entries),
        )
    return Proposal(str(entry.get("id", "")), "rooms", (), (), notes)


register("rooms", generate_rooms)
