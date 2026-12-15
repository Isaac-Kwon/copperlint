"""Turn KiCad DRC JSON into copperlint report violations.

Input is the JSON written by ``kicad-cli pcb drc --format json``. Output is a list of plain dicts that follow
the ``violation`` definition of the report schema, plus counters about how items were tied to footprints.

Item to footprint mapping, in this order:

1. item uuid is a known pad (or footprint) uuid  -> that footprint;
2. the item description names a known reference ("Pad 1 [GND] of C21 on B.Cu", "Footprint J5");
3. for items that can belong to a footprint, the footprint nearest to the item position (capped distance).

Tracks, vias, zones and board graphics are never tied to a footprint by position: they stay unmapped.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from math import hypot
from typing import Any

RULE_NAME_PREFIX = "copperlint:"
_RULE_ID_RE = re.compile(r"^[A-Z][A-Z0-9]*(-[A-Za-z0-9_]+)*$")
_COMPILED_RULE_RE = re.compile(r"\(rule '" + re.escape(RULE_NAME_PREFIX) + r"([^']+)'")
_LIMIT_ACTUAL_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?) mm; actual ([0-9]+(?:\.[0-9]+)?) mm")
_ACTUAL_ONLY_RE = re.compile(r"actual ([0-9]+(?:\.[0-9]+)?) mm")
_REF_RE = re.compile(r"(?:\bof |^Footprint )(\S+)")
_NET_RE = re.compile(r"\[([^\]]+)\]")
_PAD_RE = re.compile(r"\b[Pp]ad (?![\[<])(\S+)")
_SIDE_RE = re.compile(r"\bon ([FB])\.")
# Item kinds that are never part of a footprint, so position alone must not tie them to one.
_BOARD_LEVEL_RE = re.compile(
    r"^(Track|Via|Zone|Rule area|Segment on|Arc on|Polygon on|Rectangle on|Circle on|PCB text)"
)

NEAREST_CAP_MM = 10.0

# type -> (tier, priority). Priority only matters for SOFT.
# Severity "warning" downgrades a HARD entry to SOFT P2; "exclusion" is always dropped.
TYPE_TABLE: dict[str, tuple[str, str]] = {
    "annular_width": ("HARD", "P1"),
    "clearance": ("HARD", "P1"),
    "connection_width": ("HARD", "P1"),
    "copper_edge_clearance": ("HARD", "P1"),
    "courtyards_overlap": ("HARD", "P1"),
    "drill_out_of_range": ("HARD", "P1"),
    "hole_clearance": ("HARD", "P1"),
    "hole_to_hole": ("HARD", "P1"),
    "holes_co_located": ("HARD", "P1"),
    "isolated_copper": ("SOFT", "P2"),
    "items_not_allowed": ("HARD", "P1"),
    "malformed_courtyard": ("HARD", "P1"),
    "net_conflict": ("HARD", "P1"),
    "shorting_items": ("HARD", "P1"),
    "solder_mask_bridge": ("HARD", "P1"),
    "track_width": ("HARD", "P1"),
    "unconnected_items": ("HARD", "P1"),
    "missing_courtyard": ("SOFT", "P2"),
    "npth_inside_courtyard": ("SOFT", "P2"),
    "pth_inside_courtyard": ("SOFT", "P2"),
    "starved_thermal": ("SOFT", "P2"),
    "track_dangling": ("SOFT", "P3"),
    "via_dangling": ("SOFT", "P3"),
    "silk_edge_clearance": ("SOFT", "P3"),
    "silk_over_copper": ("SOFT", "P3"),
    "silk_overlap": ("SOFT", "P3"),
}

# Library, text and hidden-by-default checks that say little about placement. Dropped unless asked.
NOISE_TYPES: frozenset[str] = frozenset(
    {
        "footprint_filters_mismatch",
        "footprint_type_mismatch",
        "lib_footprint_issues",
        "lib_footprint_mismatch",
        "mirrored_text_on_front_layer",
        "nonmirrored_text_on_back_layer",
        "text_height",
        "text_thickness",
        "unresolved_variable",
    }
)

UNMAPPED_TIER = ("SOFT", "P3")


@dataclass(frozen=True)
class FootprintRef:
    """What the importer needs to know about a footprint. Positions are board file mm (y down)."""

    ref: str
    component_id: str
    x_mm: float
    y_mm: float
    uuid: str = ""


@dataclass(frozen=True)
class ImportOptions:
    include_unconnected: bool = False
    include_noise: bool = False
    drop_courtyards_overlap: bool = True
    """Drop DRC ``courtyards_overlap`` items: the HARD-OVERLAP rule reports the same defect with exact
    areas. Turn off to keep KiCad's own items (for example for a differential check)."""
    nearest_cap_mm: float = NEAREST_CAP_MM


@dataclass
class DrcImport:
    violations: list[dict[str, Any]] = field(default_factory=list)
    unmapped_types: dict[str, int] = field(default_factory=dict)
    dropped: dict[str, int] = field(default_factory=dict)
    # how footprint-class items were tied to a footprint: uuid / text / nearest / none
    mapping: dict[str, int] = field(default_factory=dict)
    # items that cannot belong to a footprint (tracks, vias, zones, board graphics)
    board_level_items: int = 0
    kicad_version: str = ""
    ignored_checks: list[str] = field(default_factory=list)
    items: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Violation id to ``{type, uuids}``: what a DRC exclusion is matched on. Not part of the report."""


def _norm_ref(ref: str) -> str:
    return ref.strip()


def _hint(vtype: str, description: str, items: list[Any]) -> str:
    """The row's hint. A keepout item (``items_not_allowed``) adds its items' descriptions: they name the rule
    area, which an allowance narrowed to an area needs."""
    text = f"KiCad DRC ({vtype}): {description}"
    if vtype != "items_not_allowed":
        return text
    parts = [str(i.get("description", "")) for i in items if str(i.get("description", ""))]
    return f"{text} | {' | '.join(parts)}" if parts else text


def _rule_for(vtype: str, description: str) -> str:
    m = _COMPILED_RULE_RE.search(description)
    if m and _RULE_ID_RE.match(m[1]):
        return m[1]
    safe = re.sub(r"[^A-Za-z0-9_]", "_", vtype) or "unknown"
    return f"DRC-{safe}"


def _numbers(description: str) -> tuple[float, float | None]:
    """(measured, limit) in mm; (0, None) when the text has none."""
    m = _LIMIT_ACTUAL_RE.search(description)
    if m:
        return float(m[2]), float(m[1])
    m = _ACTUAL_ONLY_RE.search(description)
    if m:
        return float(m[1]), None
    return 0.0, None


class _Index:
    def __init__(self, footprints: Sequence[FootprintRef], pad_uuid_to_ref: Mapping[str, str]) -> None:
        self.by_ref: dict[str, list[FootprintRef]] = {}
        self.by_uuid: dict[str, FootprintRef] = {}
        for fp in footprints:
            self.by_ref.setdefault(_norm_ref(fp.ref), []).append(fp)
            if fp.uuid:
                self.by_uuid[fp.uuid] = fp
        self.pad_ref: dict[str, FootprintRef] = {}
        for uuid, ref in pad_uuid_to_ref.items():
            cands = self.by_ref.get(_norm_ref(ref), [])
            if len(cands) == 1:
                self.pad_ref[uuid] = cands[0]
        self.footprints = tuple(footprints)

    @staticmethod
    def _nearest(cands: Iterable[FootprintRef], x: float, y: float) -> tuple[FootprintRef, float] | None:
        best: tuple[FootprintRef, float] | None = None
        for fp in cands:
            d = hypot(fp.x_mm - x, fp.y_mm - y)
            if best is None or d < best[1] or (d == best[1] and fp.component_id < best[0].component_id):
                best = (fp, d)
        return best

    def resolve(self, item: Mapping[str, Any], cap_mm: float) -> tuple[FootprintRef | None, str]:
        """Returns (footprint, method). method: uuid, text, nearest, none, board (board-level item)."""
        uuid = str(item.get("uuid", ""))
        hit = self.pad_ref.get(uuid) or self.by_uuid.get(uuid)
        if hit is not None:
            return hit, "uuid"
        desc = str(item.get("description", ""))
        pos = item.get("pos") or {}
        x, y = float(pos.get("x", 0.0)), float(pos.get("y", 0.0))
        for m in _REF_RE.finditer(desc):
            cands = self.by_ref.get(_norm_ref(m[1]))
            if not cands:
                continue
            if len(cands) == 1:
                return cands[0], "text"
            near = self._nearest(cands, x, y)  # duplicated references (e.g. REF**): the closest one
            if near is not None:
                return near[0], "text"
        if _BOARD_LEVEL_RE.match(desc):
            return None, "board"
        near = self._nearest(self.footprints, x, y)
        if near is not None and near[1] <= cap_mm:
            return near[0], "nearest"
        return None, "none"


def _discriminator_hash(rule: str, keys: Sequence[str], extra: str) -> str:
    payload = json.dumps([rule, sorted(keys), extra], separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def import_drc(
    report: Mapping[str, Any],
    footprints: Sequence[FootprintRef],
    pad_uuid_to_ref: Mapping[str, str],
    options: ImportOptions | None = None,
) -> DrcImport:
    opts = options or ImportOptions()
    index = _Index(footprints, pad_uuid_to_ref)
    result = DrcImport(
        kicad_version=str(report.get("kicad_version", "")),
        ignored_checks=sorted(str(c.get("key", "")) for c in report.get("ignored_checks", [])),
    )
    dropped: Counter[str] = Counter()
    unmapped: Counter[str] = Counter()
    mapping: Counter[str] = Counter({"uuid": 0, "text": 0, "nearest": 0, "none": 0})
    seen: Counter[tuple[str, str]] = Counter()
    out: list[dict[str, Any]] = []

    entries = [*report.get("violations", []), *report.get("unconnected_items", [])]
    for entry in entries:
        vtype = str(entry.get("type", ""))
        severity = str(entry.get("severity", "error"))
        description = str(entry.get("description", ""))
        items = list(entry.get("items", []))
        if severity == "exclusion":
            dropped["exclusion"] += 1
            continue
        if vtype == "unconnected_items" and not opts.include_unconnected:
            dropped["unconnected_items"] += 1
            continue
        if vtype == "courtyards_overlap" and opts.drop_courtyards_overlap:
            dropped[vtype] += 1
            continue
        if vtype in NOISE_TYPES and not opts.include_noise:
            dropped[vtype] += 1
            continue

        rule = _rule_for(vtype, " ".join([description, *(str(i.get("description", "")) for i in items)]))
        if vtype in TYPE_TABLE:
            tier, priority = TYPE_TABLE[vtype]
            if severity == "warning" and tier == "HARD":
                tier, priority = "SOFT", "P2"
        else:
            unmapped[vtype] += 1
            tier, priority = UNMAPPED_TIER

        refs: list[str] = []
        ids: list[str] = []
        nets: set[str] = set()
        pins: list[str] = []
        sides: set[str] = set()
        for item in items:
            idesc = str(item.get("description", ""))
            fp, method = index.resolve(item, opts.nearest_cap_mm)
            if method == "board":
                result.board_level_items += 1
            else:
                mapping[method] += 1
            if fp is not None and fp.component_id not in ids:
                ids.append(fp.component_id)
                refs.append(fp.ref)
            for n in _NET_RE.findall(idesc):
                if n != "<no net>":
                    nets.add(n)
            pm = _PAD_RE.search(idesc)
            if pm and fp is not None:
                pin = f"{fp.ref}.{pm[1]}"
                if pin not in pins:
                    pins.append(pin)
            sm = _SIDE_RE.search(idesc)
            if sm:
                sides.add("top" if sm[1] == "F" else "bottom")

        measured, limit = _numbers(description)
        have_numbers = limit is not None or "actual" in description
        uuids = [str(i.get("uuid", "")) for i in items]
        key = (rule, "|".join(sorted(uuids)))
        seen[key] += 1
        extra = f"{vtype}#{seen[key]}:" + chr(31).join(sorted(uuids))
        vid = f"{rule}:{_discriminator_hash(rule, ids or uuids, extra)}"

        v: dict[str, Any] = {
            "id": vid,
            "rule": rule,
            "tier": tier,
            "refs": refs,
            "ids": ids,
            "measured": measured,
            "limit": limit,
            "unit": "mm" if have_numbers else "none",
            "hint": _hint(vtype, description, items),
            "fix": [],
        }
        if tier == "HARD":
            v["magnitude_mm"] = round(abs(limit - measured), 6) if limit is not None else 0.0
        else:
            v["priority"] = priority
            v["cost"] = 0.0
        if nets:
            v["nets"] = sorted(nets)
        if pins:
            v["pins"] = pins
        if items:
            pos = items[0].get("pos") or {}
            if "x" in pos and "y" in pos:
                v["at_mm"] = [round(float(pos["x"]), 6), round(float(pos["y"]), 6)]
        if len(sides) == 1:
            v["side"] = next(iter(sides))
        elif len(sides) == 2:
            v["side"] = "both"
        out.append(v)
        result.items[vid] = {"type": vtype, "uuids": sorted(uuids)}

    out.sort(key=lambda v: (v["tier"] != "HARD", -float(v.get("magnitude_mm", 0.0)), v["id"]))
    result.violations = out
    result.dropped = dict(sorted(dropped.items()))
    result.unmapped_types = dict(sorted(unmapped.items()))
    result.mapping = dict(mapping)
    return result
