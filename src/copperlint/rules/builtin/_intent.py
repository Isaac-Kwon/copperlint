"""Reading approved intent entries and resolving component tokens for rules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic


def approved(intent: Mapping[str, Any], section: str) -> list[Mapping[str, Any]]:
    """Entries of ``section`` with ``status: approved``, in file order. Proposed entries are ignored."""
    raw: Any = intent.get(section) or []
    out: list[Mapping[str, Any]] = []
    for e in raw:
        if isinstance(e, Mapping) and e.get("status") == "approved":  # pyright: ignore[reportUnknownMemberType]
            out.append(e)  # pyright: ignore[reportUnknownArgumentType]
    return out


def as_map(x: object) -> Mapping[str, Any]:
    """``x`` when it is a mapping, else an empty mapping."""
    return x if isinstance(x, Mapping) else {}  # pyright: ignore[reportUnknownVariableType]


def resolve_token(static: BoardStatic, intent: Mapping[str, Any], token: str) -> int | None:
    """Row of the footprint a component token names: alias table first (symbol path, footprint uuid, ref),
    then the token as a reference designator. ``None`` when it names nothing or is ambiguous."""
    index = static.index
    alias = as_map(as_map(intent.get("components")).get(token))
    if alias:
        sym = alias.get("sym_path")
        if isinstance(sym, str) and sym in index:
            return index[sym]
        fpu = alias.get("fp_uuid")
        if isinstance(fpu, str) and f"fp:{fpu}" in index:
            return index[f"fp:{fpu}"]
        ref = alias.get("ref")
        return _by_ref(static, ref) if isinstance(ref, str) else None
    return _by_ref(static, token)


def _by_ref(static: BoardStatic, ref: str) -> int | None:
    rows = [i for i, fp in enumerate(static.footprints) if fp.ref == ref]
    return rows[0] if len(rows) == 1 else None
