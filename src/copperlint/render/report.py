"""Violations of a lint report, reduced to what the renderer draws."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class Mark:
    """One violation. ``number`` is its 1-based position in report order (the legend number)."""

    number: int
    id: str
    rule: str
    tier: str
    refs: tuple[str, ...]
    ids: tuple[str, ...]
    at_mm: tuple[float, float] | None
    side: str | None
    hint: str
    measured: float | None
    limit: float | None
    unit: str

    @property
    def kicad_frame(self) -> bool:
        """DRC imports carry KiCad file coordinates; rule output is board-local."""
        return self.rule.startswith("DRC-")


def marks_from_report(report: Mapping[str, Any]) -> list[Mark]:
    """Marks of a full report (``{"body": {...}}``) or of a bare body."""
    body = report.get("body", report)
    out: list[Mark] = []
    for n, v in enumerate(body.get("violations", ()), start=1):
        at = v.get("at_mm")
        out.append(
            Mark(
                number=n,
                id=str(v["id"]),
                rule=str(v["rule"]),
                tier=str(v["tier"]),
                refs=tuple(str(r) for r in v.get("refs", ())),
                ids=tuple(str(r) for r in v.get("ids", ())),
                at_mm=(float(at[0]), float(at[1])) if at else None,
                side=v.get("side"),
                hint=str(v.get("hint", "")),
                measured=v.get("measured"),
                limit=v.get("limit"),
                unit=str(v.get("unit", "")),
            )
        )
    return out


def load_marks(path: Path) -> list[Mark]:
    return marks_from_report(json.loads(Path(path).read_text(encoding="utf-8")))
