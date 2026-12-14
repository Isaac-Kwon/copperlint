"""IPC-2221B Table 6-1: smallest conductor spacing by voltage between conductors, as data.

Pure data and integer lookups, shared by the HV-SPACE rule and the ``.kicad_dru`` compiler. This is
functional spacing for non-safety DC domains, not creepage or clearance for safety (IEC 62368-1 / 60664-1).

Each table is a tuple of ``(upper bound in volts, spacing in mm)`` rows with inclusive upper bounds, plus the
extra spacing in mm per volt above the last bound (added to the last row's spacing).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from copperlint.core.units import mm_to_nm

CITATION: Final = (
    "IPC-2221B Table 6-1, electrical conductor spacing (DC or AC peak) between conductors; "
    "sea level to 3050 m, tables B1 (internal), B2 (external uncoated), B4 (external, permanent polymer "
    "coating) and A5 (external, conformal coating over the assembly)"
)

COATINGS: Final = ("none", "conformal", "polymer")


@dataclass(frozen=True, slots=True)
class SpacingTable:
    name: str
    where: str
    rows: tuple[tuple[int, str], ...]
    """``(upper bound in V, spacing in mm as text)``, inclusive bounds, ascending."""
    per_volt_mm: str
    """Added per volt above the last bound, in mm."""


B1: Final = SpacingTable(
    "B1",
    "internal conductors",
    (
        (15, "0.05"),
        (30, "0.05"),
        (50, "0.1"),
        (100, "0.1"),
        (150, "0.2"),
        (170, "0.2"),
        (250, "0.2"),
        (300, "0.2"),
        (500, "0.25"),
    ),
    "0.0025",
)
B2: Final = SpacingTable(
    "B2",
    "external conductors, uncoated",
    (
        (15, "0.1"),
        (30, "0.1"),
        (50, "0.6"),
        (100, "0.6"),
        (150, "0.6"),
        (170, "1.25"),
        (250, "1.25"),
        (300, "1.25"),
        (500, "2.5"),
    ),
    "0.005",
)
B4: Final = SpacingTable(
    "B4",
    "external conductors, permanent polymer coating",
    (
        (15, "0.05"),
        (30, "0.05"),
        (50, "0.13"),
        (100, "0.13"),
        (150, "0.4"),
        (170, "0.4"),
        (250, "0.4"),
        (300, "0.4"),
        (500, "0.8"),
    ),
    "0.00305",
)
A5: Final = SpacingTable(
    "A5",
    "external conductors, conformal coating",
    (
        (15, "0.13"),
        (30, "0.13"),
        (50, "0.13"),
        (100, "0.13"),
        (150, "0.4"),
        (170, "0.4"),
        (250, "0.4"),
        (300, "0.4"),
        (500, "0.8"),
    ),
    "0.00305",
)

TABLES: Final = (B1, B2, B4, A5)


def table_for(external: bool, coating: str) -> SpacingTable:
    """Internal layers use B1; external layers B2, or A5 / B4 under a conformal / polymer coating."""
    if not external:
        return B1
    return {"conformal": A5, "polymer": B4}.get(coating, B2)


def band_of(table: SpacingTable, delta_v: float) -> int:
    """Index of the row for a voltage difference; a value between two bounds goes to the next row, and a value
    above the last bound is ``len(rows)`` (the per-volt rule)."""
    v = Decimal(str(round(abs(delta_v), 6)))
    for i, (upper, _) in enumerate(table.rows):
        if v <= upper:
            return i
    return len(table.rows)


def band_label(table: SpacingTable, band: int) -> str:
    rows = table.rows
    if band >= len(rows):
        return f">{rows[-1][0]} V"
    if band == 0:
        return f"<={rows[0][0]} V"
    return f">{rows[band - 1][0]} V to <={rows[band][0]} V"


def spacing_nm(table: SpacingTable, delta_v: float) -> int:
    """Required spacing for a voltage difference, nm."""
    band = band_of(table, delta_v)
    if band < len(table.rows):
        return mm_to_nm(Decimal(table.rows[band][1]))
    v = Decimal(str(round(abs(delta_v), 6)))
    last = Decimal(table.rows[-1][1])
    extra = (v - table.rows[-1][0]) * Decimal(table.per_volt_mm)
    return mm_to_nm(last + extra)


def first_band_volts() -> int:
    """Upper bound of the first band (voltages above it are the ones the table is about)."""
    return B1.rows[0][0]


def _class_id(c: Mapping[str, object]) -> str:
    return str(c.get("id", ""))


def net_voltages(intent: Mapping[str, object], facts: Mapping[str, object]) -> dict[str, float]:
    """Working DC voltage of the nets that have one: an approved net class's ``voltage_v`` first (the
    the class with the later id wins when two disagree), else the facts' ``voltage_v`` of a
    power net, else 0 for a ground net. Nets without any are absent (unknown, not judged)."""
    out: dict[str, float] = {}
    nets = facts.get("nets")
    if isinstance(nets, list):
        for row in nets:  # pyright: ignore[reportUnknownVariableType]
            if not isinstance(row, Mapping):
                continue
            name = row.get("name")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if not isinstance(name, str):
                continue
            v = row.get("voltage_v")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[name] = float(v)
            elif row.get("kind") == "ground":  # pyright: ignore[reportUnknownMemberType]
                out[name] = 0.0
    classes = intent.get("net_classes")
    if isinstance(classes, list):
        rows: list[Mapping[str, object]] = [
            c  # pyright: ignore[reportUnknownVariableType]
            for c in classes  # pyright: ignore[reportUnknownVariableType]
            if isinstance(c, Mapping) and c.get("status") == "approved"  # pyright: ignore[reportUnknownMemberType]
        ]
        rows.sort(key=_class_id)
        for c in rows:
            v = c.get("voltage_v")
            names = c.get("nets")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not isinstance(names, list):
                continue
            for n in names:  # pyright: ignore[reportUnknownVariableType]
                if isinstance(n, str):
                    out[n] = float(v)
    return out
