"""TESTPOINT: the test points of a ``testpoints`` entry can be probed.

Two checks, one finding each:

* ``side``: a part is not on the entry's ``side``; without ``side``, not on the side of the first part (a
  probe or fixture reaches one side);
* ``spacing``: two parts on the same side are closer than the pitch, origin to origin.

The pitch is the entry's ``pitch_mm``, else the parameter; a per-entry ``limits`` value beats both.
``read_points`` is also what the test point generator builds from.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, Limit, Param, RuleContext, Violation
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._pattern import SECTION
from copperlint.rules.builtin.bank_cross import EntryRule, PairFinding
from copperlint.rules.params import group_key
from copperlint.rules.registry import REGISTRY

RULE_ID = "TESTPOINT"
DEFAULT_PITCH_MM = 2.54
SIDES: Mapping[str, int] = {"top": 0, "bottom": 1}

PARAMS: Mapping[str, Param] = {
    "pitch_mm": Param(
        DEFAULT_PITCH_MM,
        "mm",
        "(heuristic) smallest distance between two test points on one side, for probe access",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="higher",
    ),
}


@dataclass(frozen=True, slots=True)
class Points:
    eid: str
    parts: tuple[tuple[int, int], ...]
    """``(position in the entry, footprint row)``."""
    side: int | None
    """Required side; ``None``: that of the first part."""
    lim: Limit

    @property
    def rows(self) -> frozenset[int]:
        return frozenset(r for _, r in self.parts)


def read_points(
    static: BoardStatic, intent: Mapping[str, Any], entry: Mapping[str, Any], lim: Limit
) -> tuple[Points | None, tuple[str, ...]]:
    """The test points of an entry and the tokens that name no part. ``None`` without any part."""
    resolver = px.Resolver(static, intent)
    tokens = [str(t) for t in px.as_list(entry.get("parts"))]
    rows = [resolver.row_of_token(t) for t in tokens]
    missing = tuple(t for t, r in zip(tokens, rows, strict=True) if r is None)
    parts = tuple((i, r) for i, r in enumerate(rows) if r is not None)
    if not parts:
        return None, missing
    side = entry.get("side")
    return (
        Points(str(entry.get("id", "")), parts, None if side is None else SIDES[str(side)], lim),
        missing,
    )


def _findings(points: Points, pose: px.PoseGetter) -> list[PairFinding]:
    at = [(i, r, pose(r)) for i, r in points.parts]
    first_row, first = at[0][1], at[0][2]
    want = first[3] if points.side is None else points.side
    pitch = mm_to_nm(float(points.lim.value))
    out: list[PairFinding] = []
    for i, r, p in at:
        if p[3] != want:
            other = r if points.side is not None else first_row
            out.append(PairFinding(other, r, "side", 1, 0, "count", 1.0, i))
    for n, (_, a, p) in enumerate(at):
        for j, b, q in at[n + 1 :]:
            if p[3] != q[3]:
                continue
            d = px.hypot_round(q[0] - p[0], q[1] - p[1])
            if d < pitch:
                cost = (pitch - d) / max(pitch, 1_000_000)
                out.append(PairFinding(a, b, "spacing", d, pitch, "mm", cost, j))
    return out


class Testpoint(EntryRule):
    id = RULE_ID
    kind = "testpoints"
    params: Mapping[str, Param] = PARAMS
    invariants = frozenset({"translation", "rotation90", "rename", "local"})

    def read(
        self,
        static: BoardStatic,
        intent: Mapping[str, Any],
        entry: Mapping[str, Any],
        ctx: RuleContext,
    ) -> Points | None:
        eid = str(entry.get("id", ""))
        lim = ctx.limit_for("pitch_mm", PARAMS, (group_key(f"{SECTION}/{eid}"),))
        if lim.layer != "instance" and "pitch_mm" in entry:
            lim = Limit("pitch_mm", entry["pitch_mm"], "instance", f"{SECTION}/{eid}")
        points, missing = read_points(static, intent, entry, lim)
        for token in missing:
            ctx.unknown(f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: {token!r} names no part")
        return points

    def findings(self, static: BoardStatic, entry: Points, pose: px.PoseGetter) -> list[PairFinding]:
        return _findings(entry, pose)

    def limit_of(self, entry: Points, check: str) -> Limit | None:
        return entry.lim if check == "spacing" else None

    def checks(self, entry: Points) -> int:
        """The side of every part and the spacing of every pair."""
        n = len(entry.parts)
        return n + n * (n - 1) // 2

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found = super().violations(static, placement, routing, intent, ctx)
        # a side finding against the entry's own side names one part only
        return [replace(v, ids=v.ids[:1], refs=v.refs[:1]) if v.ids[0] == v.ids[1] else v for v in found]

    def hint(self, v: Violation) -> str:
        if v.extra.get("check") == "side":
            return f"Test point {v.refs[-1]} is on the other side; put it on the probing side by hand."
        a, b = v.refs
        return (
            f"Test points {a} and {b} are {px.fmt_mm(v.measured)} mm apart "
            f"(at least {px.fmt_mm(v.limit or 0)} mm)."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        """No side changes are available, so only spacing has an action."""
        return [] if v.extra.get("check") == "side" else super().fix_actions(v)


REGISTRY.register(Testpoint())
