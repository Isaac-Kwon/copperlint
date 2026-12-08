"""Minimal pose patcher for ``.kicad_pcb`` text: edits only the ``(at ...)`` of footprints that moved.

It rewrites, inside each changed footprint, the footprint's own ``(at x y [rot])``, every pad's ``(at x y
[angle])`` angle and every property / ``fp_text`` ``(at x y angle)`` angle (shifted by the rotation change).
Everything else in the file stays byte-identical. Text angles are assumed to be stored with the footprint's
rotation included, like pad angles (unverified for text; it needs a KiCad-saved golden).

The input file is never written: the caller gets the patched text and writes it to a separate copy. Side
changes are not written (a changed side raises ``ValueError``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from copperlint.core.model import BoardStatic, Placement
from copperlint.core.units import FULL_TURN_MDEG, deg_to_mdeg

_PATCHED_PARENTS = frozenset({"pad", "property", "fp_text"})


@dataclass(slots=True)
class _Fp:
    start: int
    end: int
    uuid: str = ""
    own_at: tuple[int, int] | None = None
    child_ats: list[tuple[int, int]] | None = None


def _scan(text: str) -> list[_Fp]:
    """Footprint blocks of the board with the spans of their ``(at ...)`` lists and their uuid."""
    out: list[_Fp] = []
    stack: list[tuple[str, int]] = []
    cur: _Fp | None = None
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
            i += 1
            continue
        if c == "(":
            j = i + 1
            while j < n and text[j] not in " \t\r\n()":
                j += 1
            head = text[i + 1 : j]
            stack.append((head, i))
            if head == "footprint" and len(stack) == 2:
                cur = _Fp(i, i, child_ats=[])
            i = j
            continue
        if c == ")":
            head, start = stack.pop()
            if cur is not None:
                parent = stack[-1][0] if stack else ""
                if head == "footprint" and len(stack) == 1:
                    cur.end = i + 1
                    out.append(cur)
                    cur = None
                elif head == "at" and parent == "footprint":
                    cur.own_at = (start, i + 1)
                elif head == "at" and parent in _PATCHED_PARENTS:
                    assert cur.child_ats is not None
                    cur.child_ats.append((start, i + 1))
                elif head in ("uuid", "tstamp") and parent == "footprint" and not cur.uuid:
                    cur.uuid = text[start + len(head) + 1 : i].strip().strip('"')
        i += 1
    return out


def _mm(nm: int) -> str:
    sign = "-" if nm < 0 else ""
    q, r = divmod(abs(nm), 1_000_000)
    frac = f"{r:06d}".rstrip("0")
    return f"{sign}{q}.{frac}" if frac else f"{sign}{q}"


def _deg(mdeg: int) -> str:
    q, r = divmod(mdeg % FULL_TURN_MDEG, 1000)
    frac = f"{r:03d}".rstrip("0")
    return f"{q}.{frac}" if frac else f"{q}"


def _shift_at(piece: str, delta: int) -> str:
    """``(at x y [a])`` with the angle shifted by ``delta`` millidegrees; position text untouched."""
    parts = piece[1:-1].split()
    ang = deg_to_mdeg(Decimal(parts[3])) if len(parts) > 3 else 0
    new = (ang + delta) % FULL_TURN_MDEG
    if len(parts) > 3:
        parts[3] = _deg(new)
    elif new:
        parts.append(_deg(new))
    return "(" + " ".join(parts) + ")"


def patch_poses(text: str, static: BoardStatic, start: Placement, result: Placement) -> str:
    """Text of the board with the changed footprints at their poses in ``result``."""
    by_uuid = {fp.fp_uuid: i for i, fp in enumerate(static.footprints)}
    ox, oy = static.origin
    edits: list[tuple[int, int, str]] = []
    seen: set[int] = set()
    for fp in _scan(text):
        row = by_uuid.get(fp.uuid)
        if row is None:
            continue
        seen.add(row)
        if int(result.side[row]) != int(start.side[row]):
            raise ValueError(f"{static.footprints[row].ref}: side changes are not written")
        x0, y0, r0 = int(start.x[row]), int(start.y[row]), int(start.rot[row])
        x1, y1, r1 = int(result.x[row]), int(result.y[row]), int(result.rot[row])
        if (x0, y0, r0) == (x1, y1, r1):
            continue
        if fp.own_at is None:
            raise ValueError(f"{static.footprints[row].ref}: footprint has no (at ...)")
        pos = f"(at {_mm(x1 + ox)} {_mm(y1 + oy)}" + (f" {_deg(r1)})" if r1 else ")")
        edits.append((fp.own_at[0], fp.own_at[1], pos))
        delta = (r1 - r0) % FULL_TURN_MDEG
        if delta:
            assert fp.child_ats is not None
            for s, e in fp.child_ats:
                edits.append((s, e, _shift_at(text[s:e], delta)))
    changed = {i for i in range(static.footprints.__len__()) if _changed(start, result, i)}
    if changed - seen:
        missing = ", ".join(sorted(static.footprints[i].ref for i in changed - seen))
        raise ValueError(f"footprints not found in the board text: {missing}")
    out = text
    for s, e, new in sorted(edits, reverse=True):
        out = out[:s] + new + out[e:]
    return out


def _changed(a: Placement, b: Placement, i: int) -> bool:
    return (int(a.x[i]), int(a.y[i]), int(a.rot[i])) != (int(b.x[i]), int(b.y[i]), int(b.rot[i]))


def changed_rows(start: Placement, result: Placement) -> Sequence[int]:
    return [i for i in range(start.n) if _changed(start, result, i)]
