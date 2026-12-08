"""Shared helpers of the proximity rules: poses, pad distances, intent lookup and the assignment solver.

Everything here is integer arithmetic on nanometres, except the final normalised cost terms. No input
or output, no KiCad. The module name starts with an underscore, so the rule loader does not import it.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

from copperlint import _native
from copperlint.core.geometry import dist, point_to_board, through_board
from copperlint.core.model import BoardStatic, Footprint, Placement, Point
from copperlint.core.units import Nm, div_round, mm_to_nm, nm_to_mm
from copperlint.intent.facts import DECAP_REACH_MM as _FACTS_REACH_MM
from copperlint.rules.base import FixAction, Side, Violation
from copperlint.rules.tokens import resolve_token

EPSILON: Final = 0.05
"""Default slope of the below-limit gradient (a parameter of the rules that shape; the solver's only)."""
DECAP_REACH_MM: Final = _FACTS_REACH_MM
"""Pad-centre distance within which a capacitor counts as the decoupling capacitor of a supply pin."""
COST_SCALE: Final = 10**9
TIE_SCALE: Final = 1 << 48
"""Distances (nm) stay far below this, so the distance only ever breaks ties between equal excess."""

Pose = tuple[int, int, int, int]
"""(x, y, rot, side) of one footprint row."""


@dataclass(frozen=True, slots=True)
class Poses:
    """Pose of every footprint row, as tuples (cheap to copy, hashable, no numpy scalars)."""

    x: tuple[int, ...]
    y: tuple[int, ...]
    rot: tuple[int, ...]
    side: tuple[int, ...]

    @classmethod
    def of(cls, placement: Placement) -> Poses:
        return cls(
            tuple(int(v) for v in placement.x),
            tuple(int(v) for v in placement.y),
            tuple(int(v) for v in placement.rot),
            tuple(int(v) for v in placement.side),
        )

    def at(self, row: int) -> Pose:
        return (self.x[row], self.y[row], self.rot[row], self.side[row])

    def moved(self, new: Mapping[int, Pose]) -> Poses:
        x, y, rot, side = list(self.x), list(self.y), list(self.rot), list(self.side)
        for r, (px, py, pr, ps) in new.items():
            x[r], y[r], rot[r], side[r] = px, py, pr, ps
        return Poses(tuple(x), tuple(y), tuple(rot), tuple(side))


PoseGetter = Callable[[int], Pose]


def overlay(base: Poses, new: Mapping[int, Pose]) -> PoseGetter:
    """Pose lookup of ``base`` with the rows in ``new`` replaced; nothing is copied."""

    def get(row: int) -> Pose:
        found = new.get(row)
        return found if found is not None else base.at(row)

    return get


def pad_centre(fp: Footprint, pad_index: int, pose: Pose) -> Point:
    x, y, rot, side = pose
    return point_to_board(fp.pads[pad_index].at, x, y, rot, side)


def hypot_round(a: int, b: int) -> int:
    """``sqrt(a^2 + b^2)`` rounded to the nearest integer (the exact tie cannot occur)."""
    n = a * a + b * b
    k = math.isqrt(n)
    return k + (1 if n > k * k + k else 0)


def pad_distance(p: Point, side_p: int, q: Point, side_q: int, thickness: Nm) -> Nm:
    """Planar distance on one side, distance through the board otherwise."""
    return through_board(p, side_p, q, side_q, thickness)


def planar(p: Point, q: Point) -> Nm:
    return dist(p, q)


def excess_cost(d: int, limit: int) -> float:
    """Unweighted lint term: how far over the limit, relative to the limit. Zero at or below it."""
    return (d - limit) / limit if d > limit else 0.0


def shaping_term(d: int, limit: int, epsilon: float) -> float:
    """The below-limit gradient term, ``epsilon * min(d, limit) / limit``. Used by the solver only."""
    return epsilon * min(d, limit) / limit


def assign_cost(d: int, limit: int) -> int:
    """Exact integer cost of a pair for the assignment: the lint excess, ``round(1e9 * max(0, d-L) / L)``,
    with the distance as a tie-break (nearer wins). It does not depend on the shaping slope, so the
    assignment, and with it the lint result, is the same whatever epsilon is."""
    return div_round(max(0, d - limit) * COST_SCALE, limit) * TIE_SCALE + d


def fmt_mm(nm: int) -> str:
    return f"{nm_to_mm(nm):.3f}"


def pair_side(side_a: int, side_b: int) -> Side:
    return ("bottom" if side_a else "top") if side_a == side_b else "both"


# --------------------------------------------------------------------------- intent and facts lookup


class Resolver:
    """Resolves intent component tokens (through ``rules.tokens``) and facts ids to rows."""

    def __init__(self, static: BoardStatic, intent: Mapping[str, Any]) -> None:
        self.static = static
        self._intent = intent

    def row_of_id(self, component_id: str) -> int | None:
        return self.static.index.get(component_id)

    def row_of_token(self, token: str) -> int | None:
        return resolve_token(self.static, self._intent, token)


def approved_entries(intent: Mapping[str, Any], rule_id: str) -> list[Mapping[str, Any]]:
    """Approved ``proximity_rules`` entries of one rule, sorted by entry id (then by position)."""
    out: list[tuple[str, int, Mapping[str, Any]]] = []
    for index, entry in enumerate(intent.get("proximity_rules") or []):
        if (
            isinstance(entry, Mapping)
            and entry.get("rule") == rule_id  # pyright: ignore[reportUnknownMemberType]
            and entry.get("status") == "approved"  # pyright: ignore[reportUnknownMemberType]
        ):
            out.append((str(entry.get("id", "")), index, entry))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    return [e for _, _, e in sorted(out, key=lambda t: (t[0], t[1]))]


def entry_params(entry: Mapping[str, Any]) -> Mapping[str, Any]:
    params = entry.get("params")
    return params if isinstance(params, Mapping) else {}  # pyright: ignore[reportUnknownVariableType]


def entry_mm(entry: Mapping[str, Any], name: str) -> int | None:
    """An entry parameter given in mm, as nm, or None when absent or not a positive number."""
    raw = entry_params(entry).get(name)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not raw > 0:
        return None
    return mm_to_nm(raw)


def pad_by_token(fp: Footprint, token: str) -> int | None:
    """Pad index of an intent pin token: the pad number first, else the pin function. Lowest index wins."""
    for i, pad in enumerate(fp.pads):
        if pad.number == token:
            return i
    for i, pad in enumerate(fp.pads):
        if pad.pinfunction == token:
            return i
    return None


def pad_by_number(fp: Footprint, number: str) -> int | None:
    for i, pad in enumerate(fp.pads):
        if pad.number == number:
            return i
    return None


def pads_on_net(fp: Footprint, net: str) -> tuple[int, ...]:
    return tuple(i for i, pad in enumerate(fp.pads) if pad.net == net)


def as_list(value: object) -> list[Any]:
    """``value`` if it is a list, else an empty list (documents are untyped)."""
    return cast("list[Any]", value) if isinstance(value, list) else []


def as_map(value: object) -> Mapping[str, Any]:
    """``value`` if it is a mapping, else an empty one."""
    return cast("Mapping[str, Any]", value) if isinstance(value, Mapping) else {}


def facts_nets(facts: Mapping[str, Any]) -> Mapping[str, str]:
    """Net name to facts net kind."""
    return {str(n["name"]): str(n["kind"]) for n in as_list(facts.get("nets"))}


def pin_token(fp: Footprint, pad_index: int) -> str:
    return f"{fp.ref}.{fp.pads[pad_index].number}"


# --------------------------------------------------------------------------- assignment


def _load_native() -> Any:
    """The optional ``copperlint_native`` module, or ``None``: not built, or ``COPPERLINT_NO_NATIVE=1``."""
    return _native.load()


_NATIVE: Any = _load_native()
NATIVE_AVAILABLE: Final[bool] = _NATIVE is not None
"""True when the assignment runs in the optional native module (results are the same either way)."""
_NATIVE_MAX_ROWS: Final = 1024
"""Beyond this many rows the native i128 potentials could, in principle, near their guard value."""


def hungarian(cost: Sequence[Sequence[int]]) -> list[int]:
    """Minimum-cost assignment of every row to a distinct column (rows <= columns), exact on ints.

    Runs in the optional native module when it is built and the input fits (cost magnitude under 2**100,
    at most 1024 rows, ints only); otherwise, and when the native side declines, in ``hungarian_py``. Both
    return the same columns, ties included.
    """
    mod = _native.NATIVE
    if mod is not None and 0 < len(cost) <= _NATIVE_MAX_ROWS:
        try:
            r = mod.hungarian(cost)
        except _native.BAD_ARGUMENT:
            r = None
        if r is not None:
            return list(r)
    return hungarian_py(cost)


def hungarian_py(cost: Sequence[Sequence[int]]) -> list[int]:
    """The pure-Python assignment (the reference the native module is tested against).

    Kuhn-Munkres with potentials. Rows are inserted in order; the minimum slack uses a strict ``<``
    and columns are scanned in increasing index, so the lowest column index wins every tie. Returns
    the column of each row.
    """
    n = len(cost)
    if n == 0:
        return []
    m = len(cost[0])
    if m < n:
        raise ValueError("need at least as many columns as rows")
    # "infinity" must exceed every slack; potentials stay within a few times (n + m) of the largest
    # cost, so scale it with the input rather than fixing it (a cost above 2**200 once found no column)
    big = max((abs(x) for row in cost for x in row), default=0)
    inf = max(1 << 200, 16 * (n + m + 1) * (big + 1))
    u = [0] * (n + 1)
    v = [0] * (m + 1)
    owner = [0] * (m + 1)  # owner[j] = row (1-based) matched to column j (1-based); 0 = free
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        owner[0] = i
        j0 = 0
        minv = [inf] * (m + 1)
        free = list(range(1, m + 1))  # columns not yet reached, in increasing order
        reached = [0]  # columns reached so far (column 0 stands for the new row)
        while True:
            row = cost[owner[j0] - 1]
            ui = u[owner[j0]]
            delta = inf
            j1 = 0
            for j in free:
                cur = row[j - 1] - ui - v[j]
                mj = minv[j]
                if cur < mj:
                    minv[j] = mj = cur
                    way[j] = j0
                if mj < delta:
                    delta = mj
                    j1 = j
            for j in reached:
                u[owner[j]] += delta
                v[j] -= delta
            for j in free:
                minv[j] -= delta
            j0 = j1
            if owner[j0] == 0:
                break
            free.remove(j0)
            reached.append(j0)
        while j0:
            j1 = way[j0]
            owner[j0] = owner[j1]
            j0 = j1
    result = [0] * n
    for j in range(1, m + 1):
        if owner[j]:
            result[owner[j] - 1] = j - 1
    return result


# --------------------------------------------------------------------------- hints


def violation_pin(v: Violation, index: int) -> str:
    return v.pins[index] if index < len(v.pins) else ""


def place_adjacent(ref: str, target_ref: str, target_pin: str) -> FixAction:
    return FixAction("place_adjacent", {"ref": ref, "target_ref": target_ref, "target_pin": target_pin})


def split_pin(token: str) -> tuple[str, str]:
    """``"U1.14"`` to ``("U1", "14")``; split at the first dot."""
    ref, _, pad = token.partition(".")
    return ref, pad
