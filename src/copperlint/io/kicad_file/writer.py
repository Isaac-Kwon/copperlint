"""Text patcher for ``.kicad_pcb`` files: new footprint poses into a copy of the original text.

Pure: text in, text out, no file access. Only footprints whose pose differs from the text are touched;
every other byte stays as it was, so ``apply_poses(text, unchanged) == text``. For a changed footprint:

* its own ``(at x y [angle])`` gets the new position and rotation (angle written only when not 0, as
  KiCad writes it);
* the ``(at x y a)`` of its direct ``pad``, ``property``, ``fp_text`` and ``text`` children get the rotation
  change added to their angle (these angles are absolute in the file; positions are footprint-local and stay);
  an angle that was written stays written, a missing angle is added only when it is not 0;
* points of zones inside the footprint (stored in board coordinates) are rotated about the old origin and
  moved with it.

New tracks (``add_tracks``) are inserted as ``(segment ...)`` items after the last existing track, via or arc
(before the closing parenthesis when there is none); nothing else in the text is touched.

Ground pours (``add_zones``, ``add_rule_areas``, ``add_vias``) are inserted the same way: zones and rule areas
after the last zone, vias after the last track; ``remove_items`` takes out a pour run's own zones, rule areas
and vias (by name prefix and uuid), whole lines, so a rerun starts from the text the run was given.

Stale copper of re-placed nets is removed by ``strip_copper`` (whole lines of its tracks, vias and zone
fills; zone outlines stay).

``split_edge_tabs`` opens the board edge where an edge connector's tab now sits: the straight Edge.Cuts item
(``gr_line``, or a ``gr_rect`` first turned into four lines) that runs through both tab ends is cut between
them, so the tab closes the outline the way KiCad needs. It runs only when asked (``--split-edge-tabs``).

Side is never written (side changes are not supported). Locks are written only by ``lock_footprints``,
which the placer calls when asked to lock the groups it packed; an offline session's holds stay holds.
Coordinates are KiCad board coordinates in nm (not the board-local model frame), angles int millidegrees.
Numbers are written as exact decimals in mm / degrees with trailing zeros stripped.
"""

from __future__ import annotations

import re
import uuid as uuidlib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from copperlint.core.geometry import rotate
from copperlint.core.model import BoardStatic, Placement, Track, Via
from copperlint.core.units import FULL_TURN_MDEG, deg_to_mdeg, mm_to_nm

if TYPE_CHECKING:
    from copperlint.solver.pour import PourZone, SplitArea

__all__ = [
    "FilePose",
    "FileVia",
    "WriterError",
    "add_rule_areas",
    "add_tracks",
    "add_vias",
    "add_zones",
    "apply_poses",
    "board_layers",
    "file_poses",
    "file_vias",
    "format_deg",
    "format_mm",
    "lock_footprints",
    "named_zones",
    "patch_board",
    "remove_items",
    "split_edge_tabs",
    "strip_copper",
    "zone_clearances",
]

_TOKEN = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+', re.DOTALL)
_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_ANGLED_CHILDREN = frozenset({"pad", "property", "fp_text", "text"})
_POINT_HEADS = frozenset({"xy", "start", "mid", "end"})


class WriterError(ValueError):
    """The text cannot be patched as asked (unknown footprint, ambiguous uuid, malformed ``at``)."""


@dataclass(frozen=True, slots=True)
class FilePose:
    """Footprint pose as written in the file: KiCad board coordinates (nm), rotation (mdeg, [0, 360000))."""

    x: int
    y: int
    rot: int


# --------------------------------------------------------------------------- number formatting


def format_mm(nm: int) -> str:
    """``nm`` as an exact decimal in mm: no exponent, trailing zeros stripped, never ``-0``."""
    if isinstance(nm, bool) or not isinstance(nm, int):
        raise TypeError(f"expected int nm, got {nm!r}")
    sign = "-" if nm < 0 else ""
    whole, frac = divmod(abs(nm), 1_000_000)
    if frac == 0:
        return f"{sign}{whole}" if whole else "0"
    return f"{sign}{whole}.{frac:06d}".rstrip("0")


def format_deg(mdeg: int) -> str:
    """``mdeg`` as an exact decimal in degrees (3 decimals at most, zeros stripped)."""
    if isinstance(mdeg, bool) or not isinstance(mdeg, int):
        raise TypeError(f"expected int millidegrees, got {mdeg!r}")
    sign = "-" if mdeg < 0 else ""
    whole, frac = divmod(abs(mdeg), 1_000)
    if frac == 0:
        return f"{sign}{whole}" if whole else "0"
    return f"{sign}{whole}.{frac:03d}".rstrip("0")


# --------------------------------------------------------------------------- span-aware scanner


@dataclass(slots=True)
class _Atom:
    start: int
    end: int
    text: str

    @property
    def value(self) -> str:
        t = self.text
        return t[1:-1] if t.startswith('"') else t


@dataclass(slots=True)
class _List:
    start: int
    end: int = -1
    items: list[_Atom | _List] = field(default_factory=lambda: [])

    @property
    def head(self) -> str:
        if self.items and isinstance(self.items[0], _Atom):
            return self.items[0].text
        return ""

    def lists(self, name: str | None = None) -> list[_List]:
        return [c for c in self.items if isinstance(c, _List) and (name is None or c.head == name)]

    def find(self, name: str) -> _List | None:
        for c in self.items:
            if isinstance(c, _List) and c.head == name:
                return c
        return None

    def atoms(self) -> list[_Atom]:
        return [c for c in self.items[1:] if isinstance(c, _Atom)]


def _top_level(text: str, heads: frozenset[str] = frozenset({"footprint"})) -> list[_List]:
    """Every list directly under the root whose head is in ``heads``, with source spans for all nested
    items. Other top-level items are skipped without building nodes (they may be most of a large board)."""
    out: list[_List] = []
    stack: list[_List] = []
    depth = 0
    skip_to: int | None = None  # skipping a non-footprint top-level item until depth falls back to this
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        if tok == "(":
            depth += 1
            if skip_to is not None:
                continue
            if depth == 2:
                stack = [_List(m.start())]
            elif depth > 2:
                node = _List(m.start())
                stack[-1].items.append(node)
                stack.append(node)
        elif tok == ")":
            depth -= 1
            if depth < 0:
                raise WriterError(f"unbalanced ')' at offset {m.start()}")
            if skip_to is not None:
                if depth <= skip_to:
                    skip_to = None
                continue
            if depth >= 1 and stack:
                done = stack.pop()
                done.end = m.end()
                if depth == 1 and done.head in heads:
                    out.append(done)
        else:
            if skip_to is not None or depth < 2:
                continue
            node_atom = _Atom(m.start(), m.end(), tok)
            top = stack[-1]
            if depth == 2 and not top.items and tok not in heads:
                stack = []
                skip_to = 1
                continue
            top.items.append(node_atom)
    if depth != 0:
        raise WriterError("unbalanced '(' in board text")
    return out


def _uuid(fp: _List) -> str | None:
    for name in ("uuid", "tstamp"):
        node = fp.find(name)
        if node is not None:
            a = node.atoms()
            if a:
                return a[0].value
    return None


def _numbers(at: _List) -> list[_Atom]:
    """The leading numeric atoms of an ``(at ...)`` list (x, y and an optional angle)."""
    out: list[_Atom] = []
    for a in at.atoms():
        if not _NUMBER.match(a.text) or len(out) == 3:
            break
        out.append(a)
    return out


def _pose_of(fp: _List) -> tuple[_List, list[_Atom], FilePose]:
    at = fp.find("at")
    nums = _numbers(at) if at is not None else []
    if at is None or len(nums) < 2:
        raise WriterError(f"footprint at offset {fp.start} has no (at x y)")
    rot = deg_to_mdeg(nums[2].text) if len(nums) > 2 else 0
    return at, nums, FilePose(mm_to_nm(nums[0].text), mm_to_nm(nums[1].text), rot)


def file_poses(text: str) -> dict[str, FilePose]:
    """Footprint uuid -> pose as written in ``text``. Raises ``WriterError`` on duplicate uuids."""
    out: dict[str, FilePose] = {}
    for fp in _top_level(text):
        uuid = _uuid(fp)
        if uuid is None:
            continue
        if uuid in out:
            raise WriterError(f"footprint uuid {uuid} appears twice")
        out[uuid] = _pose_of(fp)[2]
    return out


def board_layers(text: str) -> list[str]:
    """Names of the layers the board enables (its top-level ``(layers ...)`` table), in file order."""
    out: list[str] = []
    for table in _top_level(text, frozenset({"layers"})):
        for entry in table.lists():
            a = entry.atoms()
            if len(entry.items) >= 2 and isinstance(entry.items[0], _Atom) and len(a) >= 1:
                out.append(a[0].value)
    return out


# --------------------------------------------------------------------------- patching

_Edit = tuple[int, int, str]


def _half_turn(mdeg: int) -> int:
    """``mdeg`` in [0, 360000) as KiCad writes footprint and text angles: (-180, 180] degrees."""
    return mdeg - FULL_TURN_MDEG if mdeg > FULL_TURN_MDEG // 2 else mdeg


def _child_angle(head: str, angle: int) -> int:
    """A rotated child's angle as KiCad 10 writes it: properties in (-180, 180], pads in [0, 360), other
    texts not normalised beyond (-360, 360)."""
    if head == "property":
        return _half_turn(angle % FULL_TURN_MDEG)
    if head == "pad":
        return angle % FULL_TURN_MDEG
    while angle >= FULL_TURN_MDEG:
        angle -= FULL_TURN_MDEG
    while angle <= -FULL_TURN_MDEG:
        angle += FULL_TURN_MDEG
    return angle


def _angle_edit(at: _List, delta: int, head: str) -> _Edit | None:
    """Edit adding ``delta`` to the angle of ``at`` (inserting it when missing)."""
    nums = _numbers(at)
    if len(nums) < 2:
        raise WriterError(f"(at) without x y at offset {at.start}")
    old = deg_to_mdeg(nums[2].text) if len(nums) > 2 else 0
    new = _child_angle(head, old + delta)
    keep_zero = head != "pad"
    if len(nums) > 2:
        if new == 0 and not keep_zero:
            return (nums[1].end, nums[2].end, "")
        return (nums[2].start, nums[2].end, format_deg(new))
    if new == 0:
        return None
    return (nums[1].end, nums[1].end, f" {format_deg(new)}")


def _point_edits(node: _List, old: FilePose, new: FilePose, delta: int, out: list[_Edit]) -> None:
    """Rotate about ``old`` by ``delta`` and move to ``new`` every point list below ``node``."""
    for child in node.lists():
        if child.head in _POINT_HEADS:
            nums = _numbers(child)
            if len(nums) >= 2:
                u = mm_to_nm(nums[0].text) - old.x
                v = mm_to_nm(nums[1].text) - old.y
                ru, rv = rotate((u, v), delta) if delta else (u, v)
                out.append((nums[0].start, nums[1].end, f"{format_mm(ru + new.x)} {format_mm(rv + new.y)}"))
        else:
            _point_edits(child, old, new, delta, out)


def _footprint_edits(fp: _List, nums: list[_Atom], old: FilePose, new: FilePose) -> list[_Edit]:
    edits: list[_Edit] = []
    text = f"{format_mm(new.x)} {format_mm(new.y)}"
    if new.rot:
        text += f" {format_deg(_half_turn(new.rot))}"
    edits.append((nums[0].start, nums[-1].end, text))
    delta = _half_turn((new.rot - old.rot) % FULL_TURN_MDEG)  # KiCad rotates children by (-180, 180]
    for child in fp.lists():
        if child.head in _ANGLED_CHILDREN and delta:
            cat = child.find("at")
            if cat is not None:
                e = _angle_edit(cat, delta, child.head)
                if e is not None:
                    edits.append(e)
        elif child.head == "zone":
            _point_edits(child, old, new, delta, edits)
    return edits


def apply_poses(text: str, poses: Mapping[str, tuple[int, int, int] | FilePose]) -> str:
    """``text`` with the footprints named in ``poses`` (uuid -> (x, y, rot), KiCad board frame, nm and
    mdeg) moved there. Footprints whose pose already matches are left byte-identical."""
    wanted: dict[str, FilePose] = {}
    for uuid, p in poses.items():
        fp_pose = p if isinstance(p, FilePose) else FilePose(int(p[0]), int(p[1]), int(p[2]))
        wanted[uuid] = FilePose(fp_pose.x, fp_pose.y, fp_pose.rot % FULL_TURN_MDEG)
    if not wanted:
        return text
    edits: list[_Edit] = []
    seen: set[str] = set()
    for fp in _top_level(text):
        uuid = _uuid(fp)
        if uuid is None or uuid not in wanted:
            continue
        if uuid in seen:
            raise WriterError(f"footprint uuid {uuid} appears twice")
        seen.add(uuid)
        _at, nums, old = _pose_of(fp)
        new = wanted[uuid]
        if new != old:
            edits.extend(_footprint_edits(fp, nums, old, new))
    missing = sorted(set(wanted) - seen)
    if missing:
        raise WriterError(f"footprints not in the board text: {', '.join(missing[:5])}")
    return _apply_edits(text, edits)


def lock_footprints(text: str, uuids: Collection[str]) -> str:
    """``text`` with ``(locked yes)`` added to the footprints named in ``uuids`` (a new line after the
    ``(layer ...)`` child, same indentation). Footprints that are already locked, and every other byte, stay
    as they are."""
    wanted = set(uuids)
    if not wanted:
        return text
    edits: list[_Edit] = []
    seen: set[str] = set()
    for fp in _top_level(text):
        uuid = _uuid(fp)
        if uuid is None or uuid not in wanted:
            continue
        seen.add(uuid)
        lk = fp.find("locked")
        if any(a.text == "locked" for a in fp.atoms()) or (
            lk is not None and (not lk.atoms() or lk.atoms()[0].text != "no")
        ):
            continue
        layer = fp.find("layer")
        if layer is None:
            raise WriterError(f"footprint {uuid} has no (layer ...)")
        line_start = text.rfind("\n", 0, layer.start) + 1
        indent = text[line_start : layer.start]
        indent = indent if indent.strip() == "" else ""
        if indent:
            edits.append((layer.end, layer.end, f"\n{indent}(locked yes)"))
        else:
            edits.append((layer.end, layer.end, " (locked yes)"))
    missing = sorted(wanted - seen)
    if missing:
        raise WriterError(f"footprints not in the board text: {', '.join(missing[:5])}")
    return _apply_edits(text, edits)


def _apply_edits(text: str, edits: Sequence[_Edit]) -> str:
    if not edits:
        return text
    parts: list[str] = []
    pos = 0
    for start, end, repl in sorted(edits):
        if start < pos:
            raise WriterError("overlapping edits")  # a bug, not a user error
        parts.append(text[pos:start])
        parts.append(repl)
        pos = end
    parts.append(text[pos:])
    return "".join(parts)


def patch_board(text: str, static: BoardStatic, start: Placement, result: Placement) -> str:
    """Placer form: write every row whose ``(x, y, rot)`` differs between ``start`` and ``result``.

    Placements are board-local (model frame); ``static.origin`` is added. A side change raises
    ``WriterError`` (side changes are proposals, never written)."""
    ox, oy = static.origin
    poses: dict[str, tuple[int, int, int]] = {}
    for i, fp in enumerate(static.footprints):
        if int(start.side[i]) != int(result.side[i]):
            raise WriterError(f"{fp.ref}: side changes are not written")
        before = (int(start.x[i]), int(start.y[i]), int(start.rot[i]))
        after = (int(result.x[i]), int(result.y[i]), int(result.rot[i]))
        if before != after:
            poses[fp.fp_uuid] = (after[0] + ox, after[1] + oy, after[2])
    return apply_poses(text, poses)


# --------------------------------------------------------------------------- tracks


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def add_tracks(text: str, tracks: Sequence[Track], origin: tuple[int, int] = (0, 0)) -> str:
    """``text`` with ``tracks`` (board-local frame, ``origin`` added back) appended as segments.

    Every other byte stays as it was. A track needs a net and a uuid. The new items use the file's
    line ending and one tab of indentation, like KiCad writes them."""
    if not tracks:
        return text
    nl = "\r\n" if "\r\n" in text else "\n"
    ox, oy = origin
    items: list[str] = []
    for t in tracks:
        if t.net is None or t.uuid is None:
            raise WriterError("a new track needs a net and a uuid")
        lines = (
            "\t(segment",
            f"\t\t(start {format_mm(t.start[0] + ox)} {format_mm(t.start[1] + oy)})",
            f"\t\t(end {format_mm(t.end[0] + ox)} {format_mm(t.end[1] + oy)})",
            f"\t\t(width {format_mm(t.width)})",
            f"\t\t(layer {_quote(t.layer)})",
            f"\t\t(net {_quote(t.net)})",
            f'\t\t(uuid "{t.uuid}")',
            "\t)",
        )
        items.append(nl.join(lines))
    block = nl.join(items)
    last = _top_level(text, frozenset({"segment", "via", "arc"}))
    if last:
        at = max(n.end for n in last)
        return text[:at] + nl + block + text[at:]
    close = text.rstrip().rfind(")")
    if close < 0:
        raise WriterError("board text has no closing parenthesis")
    return text[:close] + block + nl + text[close:]


def _net_table(text: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for n in _top_level(text, frozenset({"net"})):
        a = n.atoms()
        if len(a) >= 2 and a[0].text.isdigit():
            out[int(a[0].text)] = a[1].value
    return out


def _net_of(node: _List, table: Mapping[int, str]) -> str | None:
    """Net name of a track, via or zone: ``(net "name")`` or the older ``(net N)`` through the net table."""
    n = node.find("net")
    a = n.atoms() if n is not None else []
    if not a:
        return None
    if len(a) >= 2:
        return a[1].value
    if a[0].text.startswith('"'):
        return a[0].value
    return table.get(int(a[0].text)) if a[0].text.lstrip("-").isdigit() else a[0].text


def _line_span(text: str, node: _List) -> tuple[int, int]:
    """Span of ``node`` widened to the whole lines it occupies when nothing else shares them."""
    a = text.rfind("\n", 0, node.start) + 1
    b = node.end
    if text[a : node.start].strip() == "":
        rest = text.find("\n", b)
        tail = text[b:] if rest < 0 else text[b:rest]
        if tail.strip() == "":
            return a, len(text) if rest < 0 else rest + 1
    return node.start, node.end


def strip_copper(text: str, nets: Collection[str]) -> tuple[str, dict[str, dict[str, int]]]:
    """``text`` without the tracks (segments and arcs), vias and zone fills (``filled_polygon`` items; the
    zone itself and its outline stay) of the nets in ``nets``. Returns the text and, per net that lost
    something, the counts ``{"tracks", "vias", "zone_fills"}``. Every other byte stays as it was."""
    wanted = set(nets)
    if not wanted:
        return text, {}
    table = _net_table(text)
    edits: list[_Edit] = []
    counts: dict[str, dict[str, int]] = {}

    def bump(net: str, key: str) -> None:
        counts.setdefault(net, {"tracks": 0, "vias": 0, "zone_fills": 0})[key] += 1

    for node in _top_level(text, frozenset({"segment", "arc", "via", "zone"})):
        net = _net_of(node, table)
        if net is None or net not in wanted:
            continue
        if node.head == "zone":
            for fill in node.lists("filled_polygon"):
                a, b = _line_span(text, fill)
                edits.append((a, b, ""))
                bump(net, "zone_fills")
        else:
            a, b = _line_span(text, node)
            edits.append((a, b, ""))
            bump(net, "vias" if node.head == "via" else "tracks")
    return _apply_edits(text, edits), {k: counts[k] for k in sorted(counts)}


def zone_clearances(text: str) -> list[int]:
    """The local clearance (nm) of every zone that sets one (``(connect_pads (clearance ..))``)."""
    out: list[int] = []
    for zone in _top_level(text, frozenset({"zone"})):
        cp = zone.find("connect_pads")
        node = cp.find("clearance") if cp is not None else None
        if node is not None:
            a = node.atoms()
            if a and _NUMBER.match(a[0].text):
                out.append(mm_to_nm(a[0].text))
    return out


# --------------------------------------------------------------------------- zones, rule areas, vias


def _pts_lines(pts: Sequence[IPt], origin: tuple[int, int], indent: str, nl: str) -> list[str]:
    ox, oy = origin
    xy = [f"(xy {format_mm(x + ox)} {format_mm(y + oy)})" for x, y in pts]
    rows = [" ".join(xy[k : k + 4]) for k in range(0, len(xy), 4)]
    return [f"{indent}(pts", *(f"{indent}\t{r}" for r in rows), f"{indent})"]


def _insert_after(text: str, heads: Sequence[frozenset[str]], block: str, nl: str) -> str:
    """``block`` inserted after the last top-level item of the first head set that has one, else before the
    closing parenthesis of the board."""
    for hs in heads:
        found = _top_level(text, hs)
        if found:
            at = max(n.end for n in found)
            return text[:at] + nl + block + text[at:]
    close = text.rstrip().rfind(")")
    if close < 0:
        raise WriterError("board text has no closing parenthesis")
    return text[:close] + block + nl + text[close:]


_ZONE_AFTER = (frozenset({"zone"}), frozenset({"segment", "via", "arc"}))


def add_zones(text: str, zones: Sequence[PourZone], origin: tuple[int, int] = (0, 0)) -> str:
    """``text`` with copper ``zones`` (board-local outlines, ``origin`` added back) appended after the last
    zone, unfilled. Every other byte stays as it was."""
    if not zones:
        return text
    nl = "\r\n" if "\r\n" in text else "\n"
    items: list[str] = []
    for z in zones:
        lines = [
            "\t(zone",
            f"\t\t(net {_quote(z.net)})",
            f"\t\t(layer {_quote(z.layer)})",
            f'\t\t(uuid "{z.uuid}")',
            f"\t\t(name {_quote(z.name)})",
            "\t\t(hatch edge 0.5)",
        ]
        if z.priority:
            lines.append(f"\t\t(priority {z.priority})")
        lines += [
            "\t\t(connect_pads",
            f"\t\t\t(clearance {format_mm(z.clearance)})",
            "\t\t)",
            f"\t\t(min_thickness {format_mm(z.min_thickness)})",
            "\t\t(filled_areas_thickness no)",
            "\t\t(fill",
            f"\t\t\t(thermal_gap {format_mm(z.thermal_gap)})",
            f"\t\t\t(thermal_bridge_width {format_mm(z.thermal_bridge)})",
            "\t\t\t(island_removal_mode 0)",
            "\t\t)",
            "\t\t(polygon",
            *_pts_lines(z.outline, origin, "\t\t\t", nl),
            "\t\t)",
            "\t)",
        ]
        items.append(nl.join(lines))
    return _insert_after(text, _ZONE_AFTER, nl.join(items), nl)


def add_rule_areas(text: str, areas: Sequence[SplitArea], origin: tuple[int, int] = (0, 0)) -> str:
    """``text`` with keepout rule ``areas`` that forbid copper pour only (tracks, vias, pads and footprints
    allowed), appended after the last zone. Every other byte stays as it was."""
    if not areas:
        return text
    nl = "\r\n" if "\r\n" in text else "\n"
    items: list[str] = []
    for a in areas:
        layers = " ".join(_quote(n) for n in a.layers)
        lines = [
            "\t(zone",
            f"\t\t(layers {layers})",
            f'\t\t(uuid "{a.uuid}")',
            f"\t\t(name {_quote(a.name)})",
            "\t\t(hatch edge 0.5)",
            "\t\t(connect_pads",
            "\t\t\t(clearance 0)",
            "\t\t)",
            "\t\t(min_thickness 0.25)",
            "\t\t(filled_areas_thickness no)",
            "\t\t(keepout",
            "\t\t\t(tracks allowed)",
            "\t\t\t(vias allowed)",
            "\t\t\t(pads allowed)",
            "\t\t\t(copperpour not_allowed)",
            "\t\t\t(footprints allowed)",
            "\t\t)",
            "\t\t(fill",
            "\t\t\t(thermal_gap 0.5)",
            "\t\t\t(thermal_bridge_width 0.5)",
            "\t\t)",
            "\t\t(polygon",
            *_pts_lines(a.outline, origin, "\t\t\t", nl),
            "\t\t)",
            "\t)",
        ]
        items.append(nl.join(lines))
    return _insert_after(text, _ZONE_AFTER, nl.join(items), nl)


def add_vias(text: str, vias: Sequence[Via], origin: tuple[int, int] = (0, 0)) -> str:
    """``text`` with ``vias`` (board-local frame) appended after the last track, via or arc. A via needs a
    net and a uuid. Every other byte stays as it was."""
    if not vias:
        return text
    nl = "\r\n" if "\r\n" in text else "\n"
    ox, oy = origin
    items: list[str] = []
    for v in vias:
        if v.net is None or v.uuid is None:
            raise WriterError("a new via needs a net and a uuid")
        lines = (
            "\t(via",
            f"\t\t(at {format_mm(v.at[0] + ox)} {format_mm(v.at[1] + oy)})",
            f"\t\t(size {format_mm(v.size)})",
            f"\t\t(drill {format_mm(v.drill)})",
            f"\t\t(layers {_quote(v.layers[0])} {_quote(v.layers[1])})",
            f"\t\t(net {_quote(v.net)})",
            f'\t\t(uuid "{v.uuid}")',
            "\t)",
        )
        items.append(nl.join(lines))
    return _insert_after(text, (frozenset({"segment", "via", "arc"}),), nl.join(items), nl)


@dataclass(frozen=True, slots=True)
class FileVia:
    """A via as written in the file: KiCad board coordinates (nm), net name and uuid."""

    at: IPt
    net: str | None
    uuid: str | None


def _name_of(node: _List) -> str:
    n = node.find("name")
    a = n.atoms() if n is not None else []
    return a[0].value if a else ""


def named_zones(text: str, prefix: str) -> list[tuple[str, bool]]:
    """``(name, is rule area)`` of every top-level zone whose name starts with ``prefix``, in file order."""
    return [
        (_name_of(z), z.find("keepout") is not None)
        for z in _top_level(text, frozenset({"zone"}))
        if _name_of(z).startswith(prefix)
    ]


def file_vias(text: str) -> list[FileVia]:
    """Every top-level via with its position, net and uuid, in file order."""
    table = _net_table(text)
    out: list[FileVia] = []
    for v in _top_level(text, frozenset({"via"})):
        at = _pt(v.find("at"))
        if at is not None:
            out.append(FileVia(at, _net_of(v, table), _uuid(v)))
    return out


def remove_items(
    text: str, *, zone_prefix: str, area_prefix: str, via_uuids: Collection[str]
) -> tuple[str, dict[str, int]]:
    """``text`` without the copper zones named ``zone_prefix*``, the rule areas named ``area_prefix*`` and
    the vias whose uuid is in ``via_uuids`` (whole lines). Returns the text and the counts
    ``{"zones", "rule_areas", "vias"}``. Every other byte stays as it was."""
    wanted = set(via_uuids)
    edits: list[tuple[int, int]] = []
    counts = {"zones": 0, "rule_areas": 0, "vias": 0}
    for node in _top_level(text, frozenset({"zone", "via"})):
        if node.head == "via":
            if _uuid(node) in wanted:
                edits.append(_line_span(text, node))
                counts["vias"] += 1
            continue
        name = _name_of(node)
        if node.find("keepout") is not None:
            if name.startswith(area_prefix):
                edits.append(_line_span(text, node))
                counts["rule_areas"] += 1
        elif name.startswith(zone_prefix):
            edits.append(_line_span(text, node))
            counts["zones"] += 1
    return _apply_edits(text, [(a, b, "") for a, b in edits]), counts


# --------------------------------------------------------------------------- edge tabs

_TAB_UUID_NS = uuidlib.UUID("6f1d9f3e-6c3a-4f53-9b2e-0c6f2f8d7a41")
"""Namespace of the uuids of new outline lines: derived from the replaced item, so a rerun writes the same."""

IPt = tuple[int, int]


@dataclass(frozen=True, slots=True)
class EdgeSplit:
    """What ``split_edge_tabs`` did for one tab: ``edge`` is the uuid of the Edge.Cuts item it cut, or
    ``None`` with the reason it left the outline alone."""

    ref: str
    ends: tuple[IPt, IPt]
    edge: str | None
    reason: str = ""


def _pt(node: _List | None) -> IPt | None:
    if node is None:
        return None
    a = node.atoms()
    if len(a) < 2 or not _NUMBER.match(a[0].text) or not _NUMBER.match(a[1].text):
        return None
    return (mm_to_nm(a[0].text), mm_to_nm(a[1].text))


def _edge_segments(node: _List) -> list[tuple[IPt, IPt]]:
    """The straight sides of an Edge.Cuts ``gr_line`` / ``gr_rect``, in order (empty for anything else)."""
    lay = node.find("layer")
    if lay is None or not lay.atoms() or lay.atoms()[0].value != "Edge.Cuts":
        return []
    s, e = _pt(node.find("start")), _pt(node.find("end"))
    if s is None or e is None:
        return []
    if node.head == "gr_line":
        return [(s, e)]
    c = [s, (e[0], s[1]), e, (s[0], e[1])]
    return [(c[k], c[(k + 1) % 4]) for k in range(4)]


def _on_segment(p: IPt, a: IPt, b: IPt, tol: int) -> bool:
    dx, dy = b[0] - a[0], b[1] - a[1]
    dd = dx * dx + dy * dy
    if dd == 0:
        return False
    wx, wy = p[0] - a[0], p[1] - a[1]
    t = wx * dx + wy * dy
    cr = wx * dy - wy * dx
    return 0 <= t <= dd and cr * cr <= tol * tol * dd


def _near(p: IPt, q: IPt, tol: int) -> bool:
    return (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 <= tol * tol


def _gr_line(a: IPt, b: IPt, stroke: str, locked: str, uid: str, nl: str) -> str:
    lines = [
        "(gr_line",
        f"		(start {format_mm(a[0])} {format_mm(a[1])})",
        f"		(end {format_mm(b[0])} {format_mm(b[1])})",
    ]
    if stroke:
        lines.append("		" + stroke)
    if locked:
        lines.append("		" + locked)
    lines += ['		(layer "Edge.Cuts")', f'		(uuid "{uid}")', "	)"]
    return nl.join(lines)


def split_edge_tabs(
    text: str, tabs: Sequence[tuple[str, IPt, IPt]], tol: int = 50_000
) -> tuple[str, list[EdgeSplit]]:
    """Cut the board edge between the two ends of each tab ``(ref, end, end)`` (KiCad board coordinates, nm).

    The straight Edge.Cuts item that passes within ``tol`` of both ends is replaced by lines that stop at the
    tab ends (a ``gr_rect`` becomes four lines first). A tab whose ends already end Edge.Cuts items is left
    as it is; so is a tab no single straight item runs through (an arc, a polygon, two different edges)."""
    nl = "\r\n" if "\r\n" in text else "\n"
    out: list[EdgeSplit] = []
    for ref, a, b in tabs:
        nodes = _top_level(text, frozenset({"gr_line", "gr_rect"}))
        segs = [(n, _edge_segments(n)) for n in nodes]
        ends = [p for _, ss in segs for s in ss for p in s if len(ss) == 1]
        if any(_near(a, p, tol) for p in ends) and any(_near(b, p, tol) for p in ends):
            out.append(EdgeSplit(ref, (a, b), None, "the board edge already ends at the tab"))
            continue
        hit: tuple[_List, int] | None = None
        for n, ss in segs:
            for k, (p, q) in enumerate(ss):
                if _on_segment(a, p, q, tol) and _on_segment(b, p, q, tol):
                    hit = (n, k)
                    break
            if hit is not None:
                break
        if hit is None:
            out.append(EdgeSplit(ref, (a, b), None, "no straight Edge.Cuts item runs through both tab ends"))
            continue
        node, k = hit
        ss = _edge_segments(node)
        p, q = ss[k]
        near, far = (a, b) if _dist2(p, a) <= _dist2(p, b) else (b, a)
        pieces = [(s, e) for j, (s, e) in enumerate(ss) if j != k]
        pieces[k:k] = [(p, near), (far, q)]
        stroke_n = node.find("stroke")
        stroke = text[stroke_n.start : stroke_n.end] if stroke_n is not None else ""
        locked_n = node.find("locked")
        locked = text[locked_n.start : locked_n.end] if locked_n is not None else ""
        old = _uuid(node) or f"{node.start}"
        new = [
            _gr_line(s, e, stroke, locked, str(uuidlib.uuid5(_TAB_UUID_NS, f"{old}/{j}")), nl)
            for j, (s, e) in enumerate(pieces)
            if s != e
        ]
        text = text[: node.start] + (nl + "	").join(new) + text[node.end :]
        out.append(EdgeSplit(ref, (a, b), _uuid(node) or ""))
    return text, out


def _dist2(p: IPt, q: IPt) -> int:
    return (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2
