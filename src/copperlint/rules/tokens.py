"""The one resolver of intent component tokens, used by every rule and by the placer.

A token is an alias of the intent's ``components`` table, or a bare reference designator. Identity order
(symbol path, then footprint uuid, then reference designator) follows the project's identity rules:

* an alias is tried by ``sym_path`` first. A symbol path that no footprint carries (stale after a schematic
  edit) does not end the search; the next field is tried;
* then by ``fp_uuid`` (footprint uuid, for items that exist only on the board);
* then by ``ref``, the last resort. A reference designator shared by several footprints is ambiguous and
  names nothing.

A token that is not an alias is read as a reference designator, with the same ambiguity rule.

A token that starts with ``/`` is a resolved symbol path and one that starts with ``fp:`` a footprint
uuid (the part's own id, as used in reports and by derived entries); neither needs an alias.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from copperlint.core.model import BoardStatic

Via = Literal["sym_path", "fp_uuid", "ref"]


@dataclass(frozen=True, slots=True)
class Resolution:
    """Where a token points. ``row`` is ``None`` when it names nothing or is ambiguous; ``note`` then (or when
    the match is weaker than the alias asked for) says why."""

    row: int | None
    via: Via | None = None
    note: str | None = None


def _as_map(x: object) -> Mapping[str, Any]:
    return x if isinstance(x, Mapping) else {}  # pyright: ignore[reportUnknownVariableType]


def _by_ref(static: BoardStatic, ref: str) -> tuple[int | None, str | None]:
    rows = [i for i, fp in enumerate(static.footprints) if fp.ref == ref]
    if len(rows) == 1:
        return rows[0], None
    if not rows:
        return None, f"no footprint with reference {ref}"
    return None, f"reference {ref} is shared by {len(rows)} footprints"


def resolve(static: BoardStatic, intent: Mapping[str, Any], token: str) -> Resolution:
    """Resolve ``token`` and say how."""
    index = static.index
    if token.startswith(("/", "fp:")):
        found = index.get(token)
        return (
            Resolution(found, "sym_path" if token.startswith("/") else "fp_uuid")
            if found is not None
            else Resolution(None, None, f"no component with id {token}")
        )
    alias = _as_map(_as_map(intent.get("components")).get(token))
    if not alias:
        row, note = _by_ref(static, token)
        return Resolution(row, "ref" if row is not None else None, note)
    notes: list[str] = []
    sym = alias.get("sym_path")
    if isinstance(sym, str):
        if sym in index:
            return Resolution(index[sym], "sym_path")
        notes.append(f"symbol path {sym} not on the board")
    fpu = alias.get("fp_uuid")
    if isinstance(fpu, str):
        for row, fp in enumerate(static.footprints):  # a footprint with a symbol path is keyed by the path
            if fp.fp_uuid == fpu:
                return Resolution(row, "fp_uuid", "; ".join(notes) or None)
        notes.append(f"footprint uuid {fpu} not on the board")
    ref = alias.get("ref")
    if isinstance(ref, str):
        row, why = _by_ref(static, ref)
        if row is not None:
            return Resolution(row, "ref", "; ".join([*notes, "found by reference only"]))
        notes.append(why or "")
    return Resolution(None, None, "; ".join(n for n in notes if n) or "alias names no identity")


def resolve_token(static: BoardStatic, intent: Mapping[str, Any], token: str) -> int | None:
    """Row of the footprint ``token`` names, or ``None`` (not found or ambiguous)."""
    return resolve(static, intent, token).row
