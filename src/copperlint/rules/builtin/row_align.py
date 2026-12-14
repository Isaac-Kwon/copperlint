"""ROW-ALIGN: the parts of a row stay on one line, evenly spaced and facing one way.

A ``row`` entry lists parts in order along a board axis. The first part anchors the row; each check is one
finding:

* ``offset``: offset across the axis from the first part;
* ``pitch``: distance along the axis from where place i of the row is. With ``pitch_mm`` the places are that
  far apart, toward the side the last part is on; without it they are spread evenly between the first and the
  last part;
* ``rotation``: rotation differs from ``rotation_deg``, or from the first part's without it.

``read_row`` and ``row_places`` are also what the row generator builds. ``PartRule`` is the incremental rule
for findings that may name a single part, shared with GRID-SNAP.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import FULL_TURN_MDEG, div_round, mm_to_nm
from copperlint.rules.base import Limit, Param, RuleContext, Violation
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._pattern import SECTION
from copperlint.rules.builtin.bank_cross import EntryRule, PairFinding
from copperlint.rules.params import group_key
from copperlint.rules.registry import REGISTRY

RULE_ID = "ROW-ALIGN"

PARAMS: Mapping[str, Param] = {
    "offset_tol_mm": Param(
        0.05,
        "mm",
        "(heuristic) largest offset of a row part across the row axis from the first part",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "pitch_tol_mm": Param(
        0.05,
        "mm",
        "(heuristic) largest deviation of a row part from its place along the row",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "rot_tol_deg": Param(
        0.0,
        "deg",
        "(heuristic) row parts face the same way",
        minimum=0.0,
    ),
}


class PartRule(EntryRule):
    """An ``EntryRule`` whose findings name one part when both rows of the finding are the same."""

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        entries = self._build(static, intent, ctx)
        poses = px.Poses.of(placement)
        out: list[Violation] = []
        for entry in entries:
            for f in self.findings(static, entry, poses.at):
                rows = (f.b,) if f.a == f.b else (f.a, f.b)
                keys = tuple(static.footprints[r].key for r in rows)
                at = poses.at(f.b)
                out.append(
                    Violation(
                        self.id,
                        keys,
                        tuple(static.footprints[r].ref for r in rows),
                        f"{entry.eid}|{f.channel}|{'|'.join(keys)}|{f.check}",
                        f.measured,
                        f.limit,
                        f.unit,
                        (at[0], at[1]),
                        cost=f.cost,
                        side=px.pair_side(poses.side[f.a], at[3]),
                        extra={"entry": entry.eid, "check": f.check},
                        limit_ref=self.limit_of(entry, f.check),
                    )
                )
        return out


def turn_of(a: int, b: int) -> int:
    """Smallest angle between two rotations, millidegrees."""
    d = (a - b) % FULL_TURN_MDEG
    return min(d, FULL_TURN_MDEG - d)


@dataclass(frozen=True, slots=True)
class Row:
    eid: str
    parts: tuple[tuple[int, int], ...]
    """``(position in the entry, footprint row)``."""
    along: int
    """Board axis of the row: 0 (x) or 1 (y)."""
    pitch: int | None
    """Given step, nm, unsigned."""
    rot: int | None
    """Given rotation, millidegrees."""
    limits: Mapping[str, Limit]
    rot_tol: int = 0

    @property
    def rows(self) -> frozenset[int]:
        return frozenset(r for _, r in self.parts)


def read_row(
    static: BoardStatic,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    limits: Mapping[str, Limit],
    rot_tol: int = 0,
) -> tuple[Row | None, tuple[str, ...]]:
    """The row of an entry and the tokens that name no part. ``None`` when the first part, which anchors the
    row, is missing."""
    resolver = px.Resolver(static, intent)
    tokens = [str(t) for t in px.as_list(entry.get("parts"))]
    rows = [resolver.row_of_token(t) for t in tokens]
    missing = tuple(t for t, r in zip(tokens, rows, strict=True) if r is None)
    if not rows or rows[0] is None:
        return None, missing
    pitch, rot = entry.get("pitch_mm"), entry.get("rotation_deg")
    return (
        Row(
            str(entry.get("id", "")),
            tuple((i, r) for i, r in enumerate(rows) if r is not None),
            1 if entry.get("axis") == "y" else 0,
            None if pitch is None else mm_to_nm(pitch),
            None if rot is None else round(float(rot) * 1000) % FULL_TURN_MDEG,
            limits,
            rot_tol,
        ),
        missing,
    )


def row_places(row: Row, pose: px.PoseGetter) -> list[tuple[int, int, int, int]]:
    """``(footprint row, x, y, rot)``: where each part of the row belongs, given the poses of the first and
    the last part."""
    first = pose(row.parts[0][1])
    last_i, last_row = row.parts[-1]
    span = pose(last_row)[row.along] - first[row.along]
    rot = first[2] if row.rot is None else row.rot
    out: list[tuple[int, int, int, int]] = []
    for i, r in row.parts:
        if row.pitch is not None:
            step = i * (-row.pitch if span < 0 else row.pitch)
        else:
            step = div_round(i * span, last_i) if last_i else 0
        x, y = (first[0] + step, first[1]) if row.along == 0 else (first[0], first[1] + step)
        out.append((r, x, y, rot))
    return out


def _findings(row: Row, pose: px.PoseGetter) -> list[PairFinding]:
    r0 = row.parts[0][1]
    out: list[PairFinding] = []
    for (i, _), (r, x, y, rot) in zip(row.parts, row_places(row, pose), strict=True):
        at, want = pose(r), (x, y)
        for check, axis in (("offset", 1 - row.along), ("pitch", row.along)):
            err = abs(at[axis] - want[axis])
            limit = mm_to_nm(float(row.limits[f"{check}_tol_mm"].value))
            if r != r0 and err > limit:
                cost = (err - limit) / max(limit, 1_000_000)
                out.append(PairFinding(r0, r, check, err, limit, "mm", cost, i))
        turn = turn_of(at[2], rot)
        if turn > row.rot_tol:
            out.append(PairFinding(r0, r, "rotation", turn, row.rot_tol, "deg", turn / 90_000, i))
    return out


class RowAlign(PartRule):
    id = RULE_ID
    kind = "row"
    params: Mapping[str, Param] = PARAMS
    invariants = frozenset({"translation", "rename", "local"})

    def read(
        self,
        static: BoardStatic,
        intent: Mapping[str, Any],
        entry: Mapping[str, Any],
        ctx: RuleContext,
    ) -> Row | None:
        eid = str(entry.get("id", ""))
        keys = (group_key(f"{SECTION}/{eid}"),)
        limits = {n: ctx.limit_for(n, PARAMS, keys) for n in ("offset_tol_mm", "pitch_tol_mm")}
        rot_tol = round(float(ctx.param("rot_tol_deg", PARAMS)) * 1000)
        row, missing = read_row(static, intent, entry, limits, rot_tol)
        for token in missing:
            ctx.unknown(f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: {token!r} names no part")
        return row

    def findings(self, static: BoardStatic, entry: Row, pose: px.PoseGetter) -> list[PairFinding]:
        return _findings(entry, pose)

    def limit_of(self, entry: Row, check: str) -> Limit | None:
        return entry.limits.get(f"{check}_tol_mm")

    def checks(self, entry: Row) -> int:
        """Offset and pitch of every part after the first, and their rotation (the first part's too when the
        entry gives one)."""
        n = len(entry.parts)
        return 2 * (n - 1) + (n if entry.rot is not None else n - 1)

    def hint(self, v: Violation) -> str:
        check = v.extra.get("check")
        if check == "rotation":
            return f"{v.refs[-1]} does not face the way of its row; rotate it."
        what = "off the line" if check == "offset" else "off its place along the line"
        return (
            f"{v.refs[-1]} is {what} of the row of {v.refs[0]} by {px.fmt_mm(v.measured)} mm "
            f"(limit {px.fmt_mm(v.limit or 0)} mm)."
        )


REGISTRY.register(RowAlign())
