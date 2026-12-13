"""EDGE-PITCH: the connectors of an edge rail keep the rail's pitch and line.

An ``edge_rail`` entry lists parts in rail order along one board edge. Every part after the first is compared
with the first one, which anchors the rail; each check is one finding:

* ``align``: offset across the edge from the first part;
* ``pitch``: distance along the edge from where place i of the rail is (i pitches from the first part, toward
  larger coordinates when ``ascending``);
* ``rotation``: rotation differs from the first part's.

``read_rail`` and ``rail_place`` are also what the edge rail generator builds.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import Limit, Param, RuleContext, Violation
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._pattern import SECTION
from copperlint.rules.builtin.bank_cross import EntryRule, PairFinding
from copperlint.rules.params import group_key
from copperlint.rules.registry import REGISTRY

RULE_ID = "EDGE-PITCH"
FULL_TURN = 360_000

PARAMS: Mapping[str, Param] = {
    "pitch_tol_mm": Param(
        0.05,
        "mm",
        "(heuristic) largest deviation of a rail part from its place along the edge",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "align_tol_mm": Param(
        0.05,
        "mm",
        "(heuristic) largest offset of a rail part across the edge from the first part",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "rot_tol_deg": Param(
        0.0,
        "deg",
        "(heuristic) rail parts face the same way",
        minimum=0.0,
    ),
}


@dataclass(frozen=True, slots=True)
class Rail:
    eid: str
    parts: tuple[tuple[int, int], ...]
    """``(position in the entry, footprint row)``."""
    along: int
    """Board axis along the edge: 0 (x, north and south edges) or 1 (y, west and east)."""
    pitch: int
    """Signed step along the edge, nm."""
    limits: Mapping[str, Limit]
    rot_tol: int
    """Millidegrees."""

    @property
    def rows(self) -> frozenset[int]:
        return frozenset(r for _, r in self.parts)


def read_rail(
    static: BoardStatic,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    limits: Mapping[str, Limit],
    rot_tol: int = 0,
) -> tuple[Rail | None, tuple[str, ...]]:
    """The rail of an entry and the tokens that name no part. ``None`` when the first part, which anchors the
    rail, is missing."""
    resolver = px.Resolver(static, intent)
    tokens = [str(t) for t in px.as_list(entry.get("parts"))]
    rows = [resolver.row_of_token(t) for t in tokens]
    missing = tuple(t for t, r in zip(tokens, rows, strict=True) if r is None)
    if not rows or rows[0] is None:
        return None, missing
    sign = 1 if entry.get("ascending", True) else -1
    return (
        Rail(
            str(entry.get("id", "")),
            tuple((i, r) for i, r in enumerate(rows) if r is not None),
            0 if entry.get("edge") in ("N", "S") else 1,
            sign * mm_to_nm(entry["pitch_mm"]),
            limits,
            rot_tol,
        ),
        missing,
    )


def rail_place(rail: Rail, first: px.Pose, i: int) -> tuple[int, int]:
    """Origin of place ``i`` of the rail whose first part is at ``first``."""
    step = i * rail.pitch
    return (first[0] + step, first[1]) if rail.along == 0 else (first[0], first[1] + step)


def _findings(rail: Rail, pose: px.PoseGetter) -> list[PairFinding]:
    (_, r0), rest = rail.parts[0], rail.parts[1:]
    first = pose(r0)
    out: list[PairFinding] = []
    for i, r in rest:
        at, want = pose(r), rail_place(rail, first, i)
        for check, axis, name in (
            ("align", 1 - rail.along, "align_tol_mm"),
            ("pitch", rail.along, "pitch_tol_mm"),
        ):
            err = abs(at[axis] - want[axis])
            limit = mm_to_nm(float(rail.limits[name].value))
            if err > limit:
                cost = (err - limit) / max(limit, 1_000_000)
                out.append(PairFinding(r0, r, check, err, limit, "mm", cost, i))
        d = (at[2] - first[2]) % FULL_TURN
        turn = min(d, FULL_TURN - d)
        if turn > rail.rot_tol:
            out.append(PairFinding(r0, r, "rotation", turn, rail.rot_tol, "deg", turn / 90_000, i))
    return out


class EdgePitch(EntryRule):
    id = RULE_ID
    kind = "edge_rail"
    params: Mapping[str, Param] = PARAMS
    invariants = frozenset({"translation", "rename", "local"})

    def read(
        self,
        static: BoardStatic,
        intent: Mapping[str, Any],
        entry: Mapping[str, Any],
        ctx: RuleContext,
    ) -> Rail | None:
        eid = str(entry.get("id", ""))
        keys = (group_key(f"{SECTION}/{eid}"),)
        limits = {n: ctx.limit_for(n, PARAMS, keys) for n in ("pitch_tol_mm", "align_tol_mm")}
        rot_tol = round(float(ctx.param("rot_tol_deg", PARAMS)) * 1000)
        rail, missing = read_rail(static, intent, entry, limits, rot_tol)
        for token in missing:
            ctx.unknown(f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: {token!r} names no part")
        return rail

    def findings(self, static: BoardStatic, entry: Rail, pose: px.PoseGetter) -> list[PairFinding]:
        return _findings(entry, pose)

    def limit_of(self, entry: Rail, check: str) -> Limit | None:
        return entry.limits.get(f"{check}_tol_mm")

    def checks(self, entry: Rail) -> int:
        """Align, pitch and rotation of every part after the first."""
        return 3 * (len(entry.parts) - 1)

    def hint(self, v: Violation) -> str:
        a, b = v.refs
        check = v.extra.get("check")
        if check == "rotation":
            return f"{b} is in the same edge rail as {a}; give it the same rotation."
        what = "across the edge" if check == "align" else "along the edge"
        return (
            f"{b} is off its place in the edge rail of {a} by {px.fmt_mm(v.measured)} mm {what} "
            f"(limit {px.fmt_mm(v.limit or 0)} mm)."
        )


REGISTRY.register(EdgePitch())
