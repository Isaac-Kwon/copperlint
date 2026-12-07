"""DRC exclusions a board author recorded in the KiCad project file (``.kicad_pro``), read as approvals.

KiCad stores a violation the engineer marked as excluded under ``board.design_settings.drc_exclusions``.
Each entry is the serialised marker ``<type>|<x nm>|<y nm>|<uuid>|<uuid>...`` (the type is the DRC check
key, the position the marker's board position, the uuids the items involved), or a two-element list
``[marker, comment]`` when the engineer typed a comment. For ``courtyards_overlap`` the items are the two
footprints; for hole and pad checks they are pads, and the owning footprint is found through the pad uuid.

Everything here is untrusted text: parsed, never executed. Malformed entries are skipped and counted.
Only ``courtyards_overlap`` has a native rule with the same meaning (HARD-OVERLAP, an overlapping pair of
footprint courtyards). Every other type is listed as not mapped: edge clearance in KiCad is a copper check
and the native outline rule is a part check, so they are not the same statement.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from copperlint.core.model import BoardStatic

SOURCE: Final = "kicad_drc_exclusion"
"""Provenance source of every approval or proposal derived from an exclusion."""

OVERLAP_RULE: Final = "HARD-OVERLAP"
OVERLAP_PARAM: Final = "exempt_pairs"
MAPPED_TYPES: Final[Mapping[str, str]] = {"courtyards_overlap": OVERLAP_RULE}
"""DRC type to the native rule whose finding the exclusion approves."""

NULL_UUID: Final = "00000000-0000-0000-0000-000000000000"
_PAIR_FORBIDDEN: Final = ",|"


@dataclass(frozen=True, slots=True)
class DrcExclusion:
    type: str
    x_nm: int
    y_nm: int
    uuids: tuple[str, ...]
    comment: str = ""


@dataclass(frozen=True, slots=True)
class ProjectExclusions:
    exclusions: tuple[DrcExclusion, ...] = ()
    malformed: int = 0
    """Entries that could not be read."""


@dataclass(frozen=True, slots=True)
class ExemptedPair:
    """One courtyard pair a board author approved: the two footprints and what they wrote."""

    keys: tuple[str, str]
    refs: tuple[str, str]
    comment: str = ""
    x_nm: int = 0
    y_nm: int = 0


@dataclass(frozen=True, slots=True)
class ExclusionOutcome:
    """What the exclusions of a project did to one board."""

    pairs: tuple[ExemptedPair, ...] = ()
    unmapped_types: Mapping[str, int] = field(default_factory=lambda: {})
    """Exclusions of types without a native rule of the same meaning, by DRC type."""
    unresolved: int = 0
    """Mapped exclusions whose items are not on this board (stale uuids) or are not two parts."""
    malformed: int = 0
    total: int = 0

    def notes(self) -> list[str]:
        """Plain-text lines for the run output: one per exempted pair, then the leftovers."""
        out = [
            f"{OVERLAP_RULE}: pair {p.refs[0]}|{p.refs[1]} exempt, excluded as courtyards_overlap in the "
            f"KiCad project" + (f" ({p.comment})" if p.comment else "")
            for p in self.pairs
        ]
        if self.unmapped_types:
            kinds = ", ".join(f"{t} x{n}" for t, n in sorted(self.unmapped_types.items()))
            out.append(f"KiCad project exclusions with no native rule of the same meaning: {kinds}")
        if self.unresolved:
            out.append(f"KiCad project exclusions naming no pair of parts on this board: {self.unresolved}")
        if self.malformed:
            out.append(f"KiCad project exclusions that could not be read: {self.malformed}")
        return out


def parse_exclusions(text: str) -> ProjectExclusions:
    """The exclusions of a ``.kicad_pro`` JSON text. Bad JSON or no exclusions give an empty result."""
    try:
        doc: Any = json.loads(text)
    except ValueError:
        return ProjectExclusions()
    board: Any = doc.get("board") if isinstance(doc, dict) else None  # pyright: ignore[reportUnknownMemberType]
    settings: Any = board.get("design_settings") if isinstance(board, dict) else None  # pyright: ignore[reportUnknownMemberType]
    raw: Any = settings.get("drc_exclusions") if isinstance(settings, dict) else None  # pyright: ignore[reportUnknownMemberType]
    if not isinstance(raw, list):
        return ProjectExclusions()
    out: list[DrcExclusion] = []
    bad = 0
    for entry in raw:  # pyright: ignore[reportUnknownVariableType]
        marker, comment = _split_entry(entry)
        ex = _parse_marker(marker, comment) if marker is not None else None
        if ex is None:
            bad += 1
        else:
            out.append(ex)
    return ProjectExclusions(tuple(out), bad)


def _split_entry(entry: object) -> tuple[str | None, str]:
    if isinstance(entry, str):
        return entry, ""
    if isinstance(entry, list) and entry and isinstance(entry[0], str):  # pyright: ignore[reportUnknownArgumentType]
        comment = entry[1] if len(entry) > 1 and isinstance(entry[1], str) else ""  # pyright: ignore[reportUnknownArgumentType]
        return entry[0], comment.strip()  # pyright: ignore[reportUnknownVariableType]
    return None, ""


def _parse_marker(marker: str, comment: str) -> DrcExclusion | None:
    parts = marker.split("|")
    if len(parts) < 4 or not parts[0]:
        return None
    try:
        x, y = int(parts[1]), int(parts[2])
    except ValueError:
        return None
    uuids = tuple(p.strip().lower() for p in parts[3:] if p.strip() and p.strip() != NULL_UUID)
    return DrcExclusion(parts[0], x, y, uuids, comment)


def find_project_file(board: Path) -> Path | None:
    """The ``.kicad_pro`` next to a board file (same stem), or None."""
    cand = Path(board).with_suffix(".kicad_pro")
    return cand if cand.is_file() else None


def load_exclusions(board: Path) -> ProjectExclusions:
    """Exclusions of the project beside ``board``; empty when there is no readable project file."""
    pro = find_project_file(board)
    if pro is None:
        return ProjectExclusions()
    try:
        return parse_exclusions(pro.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return ProjectExclusions()


def _owner_rows(static: BoardStatic) -> dict[str, int]:
    """Footprint or pad uuid to the footprint row."""
    rows: dict[str, int] = {}
    for i, fp in enumerate(static.footprints):
        for pad in fp.pads:
            if pad.uuid:
                rows[pad.uuid.lower()] = i
    for i, fp in enumerate(static.footprints):  # footprint uuids win over a clashing pad uuid
        if fp.fp_uuid:
            rows[fp.fp_uuid.lower()] = i
    return rows


def resolve_exclusions(static: BoardStatic, project: ProjectExclusions) -> ExclusionOutcome:
    """Map the exclusions onto ``static``: mapped types to footprint pairs, the rest counted by type."""
    owner = _owner_rows(static)
    pairs: dict[tuple[str, str], ExemptedPair] = {}
    unmapped: dict[str, int] = {}
    unresolved = 0
    for ex in project.exclusions:
        if ex.type not in MAPPED_TYPES:
            unmapped[ex.type] = unmapped.get(ex.type, 0) + 1
            continue
        rows = sorted({owner[u] for u in ex.uuids if u in owner})
        if len(rows) != 2:
            unresolved += 1
            continue
        a, b = static.footprints[rows[0]], static.footprints[rows[1]]
        if any(c in k for k in (a.key, b.key) for c in _PAIR_FORBIDDEN):
            unresolved += 1  # a key the pair list syntax cannot carry
            continue
        pair = (a.key, b.key) if a.key <= b.key else (b.key, a.key)
        if pair in pairs:
            continue
        refs = (a.ref, b.ref) if pair[0] == a.key else (b.ref, a.ref)
        pairs[pair] = ExemptedPair(pair, refs, ex.comment, ex.x_nm, ex.y_nm)
    return ExclusionOutcome(
        tuple(pairs[k] for k in sorted(pairs)),
        dict(sorted(unmapped.items())),
        unresolved,
        project.malformed,
        len(project.exclusions) + project.malformed,
    )


def approval_entry(pairs: Sequence[ExemptedPair], *, status: str) -> dict[str, Any]:
    """An intent ``rules.HARD-OVERLAP`` entry exempting ``pairs``; ``status`` is approved or proposed.

    The board author's approval is the exclusion in the project file, so the entry names that as its
    evidence; ``by`` stays ``auto`` because copperlint, not a person, wrote the entry.
    """
    return {
        "provenance": {
            "by": "auto",
            "source": SOURCE,
            "evidence": f"{len(pairs)} courtyards_overlap exclusion(s) recorded in the KiCad project file",
        },
        "status": status,
        "note": "; ".join(
            f"{p.refs[0]}|{p.refs[1]}" + (f": {p.comment}" if p.comment else "") for p in pairs
        ),
        "params": {OVERLAP_PARAM: ",".join(f"{p.keys[0]}|{p.keys[1]}" for p in pairs)},
    }


def apply_to_intent(intent: Mapping[str, Any], outcome: ExclusionOutcome) -> dict[str, Any]:
    """A copy of ``intent`` with the exempted pairs approved on HARD-OVERLAP.

    A pair list the intent already approved is kept and extended (its provenance stays, the note says
    where the extra pairs came from). An intent entry that is not approved is replaced, because the rule
    would ignore it anyway.
    """
    doc: dict[str, Any] = {k: v for k, v in intent.items()}
    if not outcome.pairs:
        return doc
    rules: dict[str, Any] = dict(doc.get("rules") or {})
    entry = approval_entry(outcome.pairs, status="approved")
    old: Any = rules.get(OVERLAP_RULE)
    if isinstance(old, dict) and old.get("status") == "approved":  # pyright: ignore[reportUnknownMemberType]
        merged: dict[str, Any] = dict(old)  # pyright: ignore[reportUnknownArgumentType]
        params: dict[str, Any] = dict(merged.get("params") or {})
        have = str(params.get(OVERLAP_PARAM, ""))
        extra = str(entry["params"][OVERLAP_PARAM])
        params[OVERLAP_PARAM] = f"{have},{extra}" if have else extra
        merged["params"] = params
        merged["note"] = "; ".join(
            x for x in (str(merged.get("note", "")), f"{SOURCE}: {entry['note']}") if x
        )
        entry = merged
    rules[OVERLAP_RULE] = entry
    doc["rules"] = rules
    return doc
