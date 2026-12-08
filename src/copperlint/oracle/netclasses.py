"""Net-class rules (track width, clearance, via size) in int nm, from a KiCad project file.

The board file does not carry class widths; they live in the ``.kicad_pro`` JSON (``net_settings.classes``,
values in mm). The file is only read. Missing or unreadable files give the defaults.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from copperlint.core.units import mm_to_nm


@dataclass(frozen=True, slots=True)
class NetClassRules:
    track_width: int = 200_000
    clearance: int = 200_000
    via_diameter: int = 600_000
    via_drill: int = 300_000

    def __post_init__(self) -> None:
        for name in ("track_width", "clearance", "via_diameter", "via_drill"):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                raise ValueError(f"{name} must be a positive int nm, got {v!r}")
        if self.via_drill >= self.via_diameter:
            raise ValueError("via_drill must be smaller than via_diameter")

    @property
    def pitch(self) -> int:
        """Track centre to track centre distance of two parallel tracks of this class."""
        return self.track_width + self.clearance


DEFAULT_CLASS: Final = "Default"


def _nm(v: Any, fallback: int) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        return fallback
    return mm_to_nm(v)


def parse_net_classes(doc: Mapping[str, Any]) -> dict[str, NetClassRules]:
    """Net classes of a parsed ``.kicad_pro`` document; always contains ``Default``."""
    base = NetClassRules()
    classes = (doc.get("net_settings") or {}).get("classes") or []
    out: dict[str, NetClassRules] = {}
    for c in classes:
        if not isinstance(c, Mapping) or not isinstance(c.get("name"), str):
            continue
        via_d = _nm(c.get("via_diameter"), base.via_diameter)
        via_h = _nm(c.get("via_drill"), base.via_drill)
        if via_h >= via_d:
            via_d, via_h = base.via_diameter, base.via_drill
        out[c["name"]] = NetClassRules(
            track_width=_nm(c.get("track_width"), base.track_width),
            clearance=_nm(c.get("clearance"), base.clearance),
            via_diameter=via_d,
            via_drill=via_h,
        )
    out.setdefault(DEFAULT_CLASS, base)
    return dict(sorted(out.items()))


def read_net_classes(board: Path) -> dict[str, NetClassRules]:
    """Net classes from ``<board stem>.kicad_pro`` next to the board (defaults when absent)."""
    pro = board.with_suffix(".kicad_pro")
    try:
        doc = json.loads(pro.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {DEFAULT_CLASS: NetClassRules()}
    if not isinstance(doc, dict):
        return {DEFAULT_CLASS: NetClassRules()}
    return parse_net_classes(doc)  # pyright: ignore[reportUnknownArgumentType]


def rules_for(classes: Mapping[str, NetClassRules], name: str) -> NetClassRules:
    return classes.get(name) or classes.get(DEFAULT_CLASS) or NetClassRules()
