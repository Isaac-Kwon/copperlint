"""Shared geometry of the ``layout_patterns`` entries: the one definition the rules check and the generators
in ``solver.patterns`` produce.

Pure integer arithmetic on board-local nm / millidegrees. A *channel table* (``array`` and ``mirror``
entries) has one row of parts per channel; the part in column ``lead`` is the channel's frame. A lattice
places the leads: ``site = lead(reference) + (col - col_ref) a + (row - row_ref) b``. The module name starts
with an underscore, so the rule loader does not import it.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

from copperlint.core.geometry import rotate
from copperlint.core.model import BoardStatic
from copperlint.core.units import FULL_TURN_MDEG, div_round, mm_to_nm
from copperlint.intent.evidence import stale_parts
from copperlint.rules.builtin._courtyard import ShapeCache, group_box
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import PoseGetter, as_list, as_map
from copperlint.rules.tokens import resolve_token

SECTION: Final = "layout_patterns"
TABLE_KINDS: Final = ("array", "mirror")

Frame = tuple[int, int, int]
"""``(x, y, rot)``: board-local nm, millidegrees."""
Rel = tuple[int, int, int]
"""``(dx, dy, drot)`` of a member about its lead at rotation 0."""
Box = tuple[int, int, int, int]
Vec = tuple[int, int]


# --------------------------------------------------------------------------- entries


def pattern_entries(
    static: BoardStatic,
    intent: Mapping[str, Any],
    kinds: Collection[str] | None = None,
    *,
    proposed: bool = False,
) -> list[Mapping[str, Any]]:
    """Usable entries of ``kinds`` in file order: approved (with ``proposed``, any status, for a dry-run
    preview) and not stale."""
    raw = [as_map(e) for e in as_list(intent.get(SECTION))] if proposed else approved(intent, SECTION)
    return [e for e in raw if e and (kinds is None or e.get("kind") in kinds) and not stale_parts(e, static)]


def rows_of(static: BoardStatic, intent: Mapping[str, Any], tokens: Sequence[Any]) -> list[int | None]:
    """Footprint row of every token; ``None`` for a null cell and for a token that names no part."""
    return [None if t is None else resolve_token(static, intent, str(t)) for t in tokens]


# --------------------------------------------------------------------------- channel table


@dataclass(frozen=True, slots=True)
class Lattice:
    a: Vec
    """Step from one channel to the next in a row, nm, board axes (y down)."""
    b: Vec | None
    """Step from one row to the next; ``None`` with one row."""
    per_row: int
    serpentine: bool = False


@dataclass(frozen=True, slots=True)
class ChannelTable:
    eid: str
    kind: str
    rows: tuple[tuple[int | None, ...], ...]
    """Footprint rows per channel, per column; ``None``: no such member (or an unresolved token)."""
    channel_ids: tuple[str, ...]
    roles: tuple[str, ...]
    lead: int
    reference: int
    relation: str | None
    """``mirror_x`` / ``mirror_y`` for a mirror."""
    axis_nm: int | None
    """Mirror axis, board-local; ``None``: free."""
    lattice: Lattice | None

    def lead_row(self, k: int) -> int | None:
        return self.rows[k][self.lead]

    def members(self, k: int) -> list[tuple[int, int]]:
        """``(column, row)`` of the channel's members."""
        return [(j, r) for j, r in enumerate(self.rows[k]) if r is not None]


def lattice_of(raw: object, count: int) -> Lattice | None:
    """The lattice block of an entry for ``count`` channels; ``None`` when absent or not usable."""
    lat = as_map(raw)
    if "pitch_mm" not in lat:
        return None
    a = _vec(lat["pitch_mm"])
    per_row = int(lat.get("per_row", count))
    b = _vec(lat["row_pitch_mm"]) if "row_pitch_mm" in lat else None
    if a == (0, 0) or per_row < 1 or (b is None and per_row < count):
        return None
    if b is not None and a[0] * b[1] - a[1] * b[0] == 0:
        if per_row < count:
            return None
        b = None
    return Lattice(a, b, per_row, lat.get("order") == "serpentine")


def _vec(v: object) -> Vec:
    x, y = cast("list[float]", v)
    return mm_to_nm(x), mm_to_nm(y)


def channel_table(
    static: BoardStatic, intent: Mapping[str, Any], entry: Mapping[str, Any]
) -> tuple[ChannelTable | None, tuple[str, ...]]:
    """The table of an ``array`` or ``mirror`` entry and the tokens that name no part. The table is ``None``
    when its shape is unusable (the intent linter reports why). An axis is taken from KiCad coordinates."""
    channels = [as_map(c) for c in as_list(entry.get("channels"))]
    parts = [as_list(c.get("parts")) for c in channels]
    lead, ref = int(entry.get("lead", 0)), int(entry.get("reference", 0))
    kind = str(entry.get("kind"))
    if (
        kind not in TABLE_KINDS
        or not parts
        or any(len(p) != len(parts[0]) for p in parts)
        or not 0 <= lead < len(parts[0])
        or not 0 <= ref < len(parts)
        or (kind == "mirror" and len(parts) != 2)
    ):
        return None, ()
    rows: list[tuple[int | None, ...]] = []
    unresolved: list[str] = []
    for tokens in parts:
        found = rows_of(static, intent, tokens)
        unresolved += [str(t) for t, r in zip(tokens, found, strict=True) if t is not None and r is None]
        rows.append(tuple(found))
    relation = str(entry["relation"]) if kind == "mirror" else None
    axis: int | None = None
    if relation is not None and "axis_mm" in entry:
        axis = mm_to_nm(entry["axis_mm"]) - static.origin[0 if relation == "mirror_x" else 1]
    table = ChannelTable(
        str(entry.get("id", "")),
        kind,
        tuple(rows),
        tuple(str(c.get("id", "")) for c in channels),
        tuple(str(r) for r in as_list(entry.get("roles"))),
        lead,
        ref,
        relation,
        axis,
        lattice_of(entry.get("lattice"), len(rows)) if kind == "array" else None,
    )
    return table, tuple(unresolved)


# --------------------------------------------------------------------------- frames and expected poses


def rel_of(lead: Frame, member: Frame) -> Rel:
    """``member`` about ``lead``: the offset turned back by the lead's rotation, and the rotation relative."""
    dx, dy = rotate((member[0] - lead[0], member[1] - lead[1]), -lead[2])
    return dx, dy, (member[2] - lead[2]) % FULL_TURN_MDEG


def compose(frame: Frame, rel: Rel) -> Frame:
    """The member's pose when its lead is at ``frame`` (exact at quarter turns)."""
    dx, dy = rotate((rel[0], rel[1]), frame[2])
    return frame[0] + dx, frame[1] + dy, (frame[2] + rel[2]) % FULL_TURN_MDEG


def mirror_pose(relation: str, ref_lead: Frame, copy_lead: Frame, member: Frame) -> Frame:
    """Where ``member`` of the reference channel goes in a mirrored copy whose lead is at ``copy_lead``."""
    dx, dy = member[0] - ref_lead[0], member[1] - ref_lead[1]
    if relation == "mirror_x":
        return copy_lead[0] - dx, copy_lead[1] + dy, (FULL_TURN_MDEG // 2 - member[2]) % FULL_TURN_MDEG
    if relation == "mirror_y":
        return copy_lead[0] + dx, copy_lead[1] - dy, -member[2] % FULL_TURN_MDEG
    raise ValueError(f"unknown mirror relation {relation!r}")


def mirror_about(relation: str, axis_nm: int, pose: Frame) -> Frame:
    """``pose`` reflected about the vertical (``mirror_x``) or horizontal axis at ``axis_nm``."""
    x, y, rot = pose
    at = (2 * axis_nm - x, y) if relation == "mirror_x" else (x, 2 * axis_nm - y)
    turn = FULL_TURN_MDEG // 2 if relation == "mirror_x" else 0
    return at[0], at[1], (turn - rot) % FULL_TURN_MDEG


def frame_of(pose: PoseGetter, row: int) -> Frame:
    x, y, rot, _ = pose(row)
    return x, y, rot


def expected_poses(
    table: ChannelTable, pose: PoseGetter, k: int, frame: Frame | None = None
) -> dict[int, Frame]:
    """Expected pose of every member of channel ``k`` present in the reference channel too (by row), with the
    channel's lead at ``frame`` (default: where it is now). Empty without both leads."""
    ref = table.reference
    ref_row, row = table.lead_row(ref), table.lead_row(k)
    if ref_row is None or row is None:
        return {}
    ref_lead = frame_of(pose, ref_row)
    at = frame if frame is not None else frame_of(pose, row)
    out: dict[int, Frame] = {}
    for j, member in table.members(k):
        source = table.rows[ref][j]
        if source is None:
            continue
        m = frame_of(pose, source)
        if k != ref and table.relation is not None:
            out[member] = mirror_pose(table.relation, ref_lead, at, m)
        else:
            out[member] = compose(at, rel_of(ref_lead, m))
    return out


# --------------------------------------------------------------------------- lattice


def site_coords(lat: Lattice, i: int) -> tuple[int, int]:
    """``(col, row)`` of traversal index ``i``; a serpentine reverses the odd rows."""
    row, col = divmod(i, lat.per_row)
    if lat.serpentine and row % 2:
        col = lat.per_row - 1 - col
    return col, row


def rank_of(lat: Lattice, col: int, row: int) -> int:
    """Traversal index of a site (the inverse of ``site_coords``)."""
    if lat.serpentine and row % 2:
        col = lat.per_row - 1 - col
    return row * lat.per_row + col


def site_point(lat: Lattice, anchor: Vec, reference: int, col: int, row: int) -> Vec:
    """The point of site ``(col, row)`` when the channel ``reference`` sits at ``anchor``."""
    c0, r0 = site_coords(lat, reference)
    bx, by = lat.b if lat.b is not None else (0, 0)
    return (
        anchor[0] + (col - c0) * lat.a[0] + (row - r0) * bx,
        anchor[1] + (col - c0) * lat.a[1] + (row - r0) * by,
    )


def site(lat: Lattice, anchor: Vec, reference: int, i: int) -> Vec:
    return site_point(lat, anchor, reference, *site_coords(lat, i))


def nearest_site(lat: Lattice, anchor: Vec, reference: int, p: Vec) -> tuple[int, int]:
    """``(col, row)`` of the site nearest ``p``, solved in the lattice basis (rounded half to even)."""
    c0, r0 = site_coords(lat, reference)
    dx, dy = p[0] - anchor[0], p[1] - anchor[1]
    ax, ay = lat.a
    if lat.b is None:
        return c0 + div_round(dx * ax + dy * ay, ax * ax + ay * ay), r0
    bx, by = lat.b
    det = ax * by - ay * bx
    sign = 1 if det > 0 else -1
    n = div_round((dx * by - dy * bx) * sign, det * sign)
    m = div_round((ax * dy - ay * dx) * sign, det * sign)
    return c0 + n, r0 + m


# --------------------------------------------------------------------------- boxes


def part_box(cache: ShapeCache, row: int, x: int, y: int, rot: int, side: int) -> Box | None:
    """Courtyard box of a part at a pose (its pad boxes without a courtyard); ``None`` with neither."""
    box = group_box(cache.place(row, x, y, rot, side).both)
    return box if box is not None else group_box([p for _, p in cache.pads(row, x, y, rot, side)])


def channel_box(cache: ShapeCache, table: ChannelTable, pose: PoseGetter, k: int) -> Box | None:
    """Union of the member boxes of channel ``k``."""
    boxes = [b for _, r in table.members(k) if (b := part_box(cache, r, *pose(r))) is not None]
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )
