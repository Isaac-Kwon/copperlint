"""Room for a track between neighbouring parts: the gap the assembly and, on a board assembled in steps, the
placer ask for. The gap is the base gap of DFA-SPACE for the search only; reports keep their own rule set."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from copperlint.core.units import nm_to_mm
from copperlint.intent.assembly.params import Params, from_doc
from copperlint.oracle.netclasses import DEFAULT_CLASS, NetClassRules, read_net_classes
from copperlint.rules.registry import RuleSet

FALLBACK_NM: Final = NetClassRules().pitch
"""Track width plus clearance of a board without a project file: 0.2 + 0.2 mm, KiCad's defaults."""


def board_gap(board: Path | None) -> int:
    """Track width plus clearance of the project's Default net class, nm (``FALLBACK_NM`` without one)."""
    return read_net_classes(board)[DEFAULT_CLASS].pitch if board is not None else FALLBACK_NM


def plan_gap(params: Params, track_gap_nm: int) -> int:
    """The plan's own ``place.part_gap_mm``, else the board's track gap."""
    return track_gap_nm if params.place_part_gap_nm is None else params.place_part_gap_nm


def spaced(rs: RuleSet, gap_nm: int) -> RuleSet:
    """``rs`` with ``gap_nm`` as the base gap of DFA-SPACE. A gap the rule set already carries stays, and an
    approved one of the intent beats both."""
    if "gap_mm" in rs.param_overrides.get("DFA-SPACE", {}) or all(r.id != "DFA-SPACE" for r in rs.rules):
        return rs
    return rs.with_param_overrides({"DFA-SPACE": {"gap_mm": nm_to_mm(gap_nm)}})


def assembled_gap(doc: Mapping[str, Any] | None, board: Path | None) -> int | None:
    """The gap the placer keeps on a board whose assembly plan ``doc`` has put a cluster together; None when
    there is no plan, it is another board's, or none of its clusters is staged or placed yet."""
    if doc is None or (board is not None and (doc.get("board") or {}).get("file") != board.name):
        return None
    if all(c.get("status") not in ("staged", "placed") for c in doc.get("clusters") or ()):
        return None
    return plan_gap(from_doc(doc.get("params")), board_gap(board))
