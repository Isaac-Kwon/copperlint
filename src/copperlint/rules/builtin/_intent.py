"""Reading approved intent entries and resolving component tokens for rules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.units import mm_to_nm
from copperlint.rules.tokens import resolve_token

__all__ = ["approved", "as_map", "resolve_token"]


def approved(intent: Mapping[str, Any], section: str) -> list[Mapping[str, Any]]:
    """Entries of ``section`` with ``status: approved``, in file order. Proposed entries are ignored."""
    raw: Any = intent.get(section) or []
    out: list[Mapping[str, Any]] = []
    for e in raw:
        if isinstance(e, Mapping) and e.get("status") == "approved":  # pyright: ignore[reportUnknownMemberType]
            out.append(e)  # pyright: ignore[reportUnknownArgumentType]
    return out


def edge_overhang(anchor: Mapping[str, Any]) -> int:
    """How far (nm) an anchor's courtyard reaches past its board edge: ``overhang_mm``, or minus ``inset_mm``
    when the part stands inside the edge; 0 on the edge line."""

    def length(key: str) -> int:
        v = anchor.get(key)
        return mm_to_nm(v) if isinstance(v, int | float) and not isinstance(v, bool) else 0

    return length("overhang_mm") - length("inset_mm")


def as_map(x: object) -> Mapping[str, Any]:
    """``x`` when it is a mapping, else an empty mapping."""
    return x if isinstance(x, Mapping) else {}  # pyright: ignore[reportUnknownVariableType]
