"""GRID-SNAP: the parts of a tidy set sit on the placement grid and, if asked, face one way.

A ``tidy`` entry lists parts. Each check is one finding:

* ``snap``: distance from the part's origin to the nearest grid point. The pitch is the entry's ``grid_mm``,
  else the board's ``placement_grid_mm``; the grid starts at the board's grid origin;
* ``rotation``: with ``rotation: same``, rotation differs from the first listed part's.

``read_tidy`` and ``grid_point`` are also what the tidy generator builds.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from copperlint.core.model import BoardStatic
from copperlint.core.units import div_round, mm_to_nm
from copperlint.rules.base import Limit, Param, RuleContext, Violation
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._pattern import SECTION
from copperlint.rules.builtin.bank_cross import PairFinding
from copperlint.rules.builtin.row_align import PartRule, turn_of
from copperlint.rules.params import group_key
from copperlint.rules.registry import REGISTRY

RULE_ID = "GRID-SNAP"
DEFAULT_GRID_MM: Final = 0.1
"""The default of ``board.placement_grid_mm``."""

PARAMS: Mapping[str, Param] = {
    "snap_tol_mm": Param(
        0.05,
        "mm",
        "(heuristic) largest distance of a part origin from the nearest grid point",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class Tidy:
    eid: str
    parts: tuple[tuple[int, int], ...]
    """``(position in the entry, footprint row)``."""
    grid: int
    origin: tuple[int, int]
    """Grid origin, board-local nm."""
    anchor: int | None
    """Row whose rotation the others take (``rotation: same``), else ``None``."""
    limit: Limit | None = None

    @property
    def rows(self) -> frozenset[int]:
        return frozenset(r for _, r in self.parts)


def read_tidy(
    static: BoardStatic,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    limit: Limit | None = None,
) -> tuple[Tidy | None, tuple[str, ...]]:
    """The tidy set of an entry and the tokens that name no part. With ``rotation: same`` the set needs its
    first part, whose rotation the others take."""
    resolver = px.Resolver(static, intent)
    tokens = [str(t) for t in px.as_list(entry.get("parts"))]
    rows = [resolver.row_of_token(t) for t in tokens]
    missing = tuple(t for t, r in zip(tokens, rows, strict=True) if r is None)
    parts = tuple((i, r) for i, r in enumerate(rows) if r is not None)
    same = entry.get("rotation") == "same"
    if not parts or (same and rows[0] is None):
        return None, missing
    board = px.as_map(intent.get("board"))
    pitch = entry.get("grid_mm") or board.get("placement_grid_mm") or DEFAULT_GRID_MM
    raw = px.as_list(board.get("grid_origin_mm"))
    ox, oy = static.origin
    if len(raw) == 2:
        gx, gy = mm_to_nm(raw[0]), mm_to_nm(raw[1])
    else:
        gx, gy = static.grid_origin or (0, 0)
    return (
        Tidy(
            str(entry.get("id", "")),
            parts,
            max(1, mm_to_nm(pitch)),
            (gx - ox, gy - oy),
            rows[0] if same else None,
            limit,
        ),
        missing,
    )


def grid_point(tidy: Tidy, x: int, y: int) -> tuple[int, int]:
    """The grid point nearest to ``(x, y)``."""
    ox, oy = tidy.origin
    return ox + div_round(x - ox, tidy.grid) * tidy.grid, oy + div_round(y - oy, tidy.grid) * tidy.grid


def _findings(tidy: Tidy, pose: px.PoseGetter) -> list[PairFinding]:
    assert tidy.limit is not None
    limit = mm_to_nm(float(tidy.limit.value))
    out: list[PairFinding] = []
    for i, r in tidy.parts:
        at = pose(r)
        gx, gy = grid_point(tidy, at[0], at[1])
        err = px.hypot_round(at[0] - gx, at[1] - gy)
        if err > limit:
            cost = (err - limit) / max(limit, 1_000_000)
            out.append(PairFinding(r, r, "snap", err, limit, "mm", cost, i))
        if tidy.anchor is not None and r != tidy.anchor:
            turn = turn_of(at[2], pose(tidy.anchor)[2])
            if turn:
                out.append(PairFinding(tidy.anchor, r, "rotation", turn, 0, "deg", turn / 90_000, i))
    return out


class GridSnap(PartRule):
    id = RULE_ID
    kind = "tidy"
    params: Mapping[str, Param] = PARAMS
    invariants = frozenset({"rename", "local"})

    def read(
        self,
        static: BoardStatic,
        intent: Mapping[str, Any],
        entry: Mapping[str, Any],
        ctx: RuleContext,
    ) -> Tidy | None:
        eid = str(entry.get("id", ""))
        limit = ctx.limit_for("snap_tol_mm", PARAMS, (group_key(f"{SECTION}/{eid}"),))
        tidy, missing = read_tidy(static, intent, entry, limit)
        for token in missing:
            ctx.unknown(f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: {token!r} names no part")
        return tidy

    def findings(self, static: BoardStatic, entry: Tidy, pose: px.PoseGetter) -> list[PairFinding]:
        return _findings(entry, pose)

    def limit_of(self, entry: Tidy, check: str) -> Limit | None:
        return entry.limit if check == "snap" else None

    def checks(self, entry: Tidy) -> int:
        """The grid position of every part and, with one rotation, that of every part after the first."""
        n = len(entry.parts)
        return n + (n - 1 if entry.anchor is not None else 0)

    def hint(self, v: Violation) -> str:
        if v.extra.get("check") == "rotation":
            return f"{v.refs[-1]} is in the same tidy set as {v.refs[0]}; give it the same rotation."
        return (
            f"{v.refs[0]} is {px.fmt_mm(v.measured)} mm off the placement grid "
            f"(limit {px.fmt_mm(v.limit or 0)} mm)."
        )


REGISTRY.register(GridSnap())
