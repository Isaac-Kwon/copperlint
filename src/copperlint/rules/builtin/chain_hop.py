"""CHAIN-HOP: the hops of a daisy chain are even and go forward.

A ``chain`` entry of ``layout_patterns`` lists links ``from`` pin to ``to`` pin in chain order. Two checks:

* ``uniform`` (with three hops or more): a hop (pad to pad) longer than ``hop_ratio_max`` times the lower
  median hop of the chain (measured: the hop);
* ``backtrack``: with an ``array`` or a ``lattice``, the ``to`` part is not on the site that follows the
  ``from`` part's site (measured: how many sites off, a count); with an ``axis``, the ``to`` part lies behind
  the ``from`` part (measured: the backwards distance). Without any of the three there is no direction.

Placement-dependent: a move recomputes the entries that hold a moved part, so the sum of deltas equals the
full evaluation exactly. The reading of an entry and the site ranking are also what the chain generator uses.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Unit,
    Violation,
)
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin import _prox as px
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "CHAIN-HOP"
MIN_UNIFORM_HOPS: Final = 3
AXES: Final[Mapping[str, tuple[int, int]]] = {"N": (0, -1), "E": (1, 0), "S": (0, 1), "W": (-1, 0)}
"""Unit vector of a compass direction in board axes (y down)."""

PARAMS: Mapping[str, Param] = {
    "hop_ratio_max": Param(
        1.5,
        "ratio",
        "(heuristic) longest hop of a daisy chain against the median hop; no document gives a number",
        minimum=1.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "backtrack_tol_mm": Param(
        0.0,
        "mm",
        "(heuristic) how far the next part of a chain with an axis may lie behind the one before it",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}


# --------------------------------------------------------------------------- reading entries


@dataclass(frozen=True, slots=True)
class Link:
    a: int
    """Footprint row of the ``from`` part."""
    a_pad: int
    b: int
    b_pad: int


@dataclass(frozen=True, slots=True)
class Chain:
    eid: str
    links: tuple[Link, ...]
    array: str | None
    lattice: pat.Lattice | None
    """The lattice the sites are ranked on: the array's, else the entry's own."""
    anchor: int
    """Footprint row that sits on site ``reference`` of the lattice."""
    reference: int
    axis: tuple[int, int] | None

    @property
    def parts(self) -> tuple[int, ...]:
        """Chained footprint rows in link order."""
        return (self.links[0].a, *(k.b for k in self.links))

    def rank(self, pose: px.PoseGetter, row: int) -> int:
        """Traversal index of the lattice site nearest ``row``."""
        assert self.lattice is not None
        ax, ay, _, _ = pose(self.anchor)
        x, y, _, _ = pose(row)
        col, line = pat.nearest_site(self.lattice, (ax, ay), self.reference, (x, y))
        return pat.rank_of(self.lattice, col, line)


def read_chain(
    static: BoardStatic, intent: Mapping[str, Any], entry: Mapping[str, Any]
) -> tuple[Chain | None, str]:
    """The entry as a chain of pads; ``None`` and why when a link does not resolve or the path breaks."""
    links: list[Link] = []
    for n, raw in enumerate(px.as_list(entry.get("links"))):
        ends: list[tuple[int, int]] = []
        for key in ("from", "to"):
            token = str(px.as_map(raw).get(key))
            comp, _, pin = token.partition(".")
            row = resolve_token(static, intent, comp)
            pad = None if row is None else px.pad_by_token(static.footprints[row], pin)
            if row is None or pad is None:
                return None, f"link {n}: {token!r} names no pin on the board"
            ends.append((row, pad))
        link = Link(*ends[0], *ends[1])
        if links and links[-1].b != link.a:
            return None, f"link {n} does not start where the link before it ends"
        links.append(link)
    if not links:
        return None, "no links"
    array = str(entry["array"]) if "array" in entry else None
    lattice: pat.Lattice | None = None
    anchor, reference = links[0].a, 0
    axis: tuple[int, int] | None = None
    if array is not None:
        found = [e for e in pat.pattern_entries(static, intent, ("array",)) if e.get("id") == array]
        table = pat.channel_table(static, intent, found[0])[0] if found else None
        lead = None if table is None else table.lead_row(table.reference)
        if table is not None and lead is not None:
            lattice, anchor, reference = table.lattice, lead, table.reference
    elif "lattice" in entry:
        lattice = pat.lattice_of(entry["lattice"], len(links) + 1)
    elif "axis" in entry:
        axis = AXES[str(entry["axis"])]
    return Chain(str(entry.get("id", "")), tuple(links), array, lattice, anchor, reference, axis), ""


def pad_hop(static: BoardStatic, pose: px.PoseGetter, link: Link) -> int:
    pa = px.pad_centre(static.footprints[link.a], link.a_pad, pose(link.a))
    pb = px.pad_centre(static.footprints[link.b], link.b_pad, pose(link.b))
    return px.hypot_round(pb[0] - pa[0], pb[1] - pa[1])


def lower_median(values: Sequence[int]) -> int:
    return sorted(values)[(len(values) - 1) // 2]


# --------------------------------------------------------------------------- findings


@dataclass(frozen=True, slots=True)
class _Item:
    chain: Chain
    ratio: Limit
    tol: Limit


@dataclass(frozen=True, slots=True)
class _Finding:
    link: int
    check: str
    measured: int
    limit: int
    unit: Unit
    cost: float


def _findings(static: BoardStatic, item: _Item, pose: px.PoseGetter) -> list[_Finding]:
    chain = item.chain
    out: list[_Finding] = []
    hops = [pad_hop(static, pose, k) for k in chain.links]
    if len(hops) >= MIN_UNIFORM_HOPS:
        limit = round(float(item.ratio.value) * lower_median(hops))
        for i, h in enumerate(hops):
            if h > limit:
                out.append(_Finding(i, "uniform", h, limit, "mm", (h - limit) / max(limit, 1_000_000)))
    tol = mm_to_nm(float(item.tol.value))
    for i, k in enumerate(chain.links):
        if chain.lattice is not None:
            off = abs(chain.rank(pose, k.b) - chain.rank(pose, k.a) - 1)
            if off:
                out.append(_Finding(i, "backtrack", off, 0, "count", float(off)))
        elif chain.axis is not None:
            pa, pb = pose(k.a), pose(k.b)
            back = -((pb[0] - pa[0]) * chain.axis[0] + (pb[1] - pa[1]) * chain.axis[1])
            if back > tol:
                out.append(_Finding(i, "backtrack", back, tol, "mm", (back - tol) / max(tol, 1_000_000)))
    return sorted(out, key=lambda f: (f.link, f.check))


def _build(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> tuple[_Item, ...] | None:
    """The usable chains; ``None`` when there is no approved chain entry at all."""
    entries = pat.pattern_entries(static, intent, ("chain",))
    if not entries:
        return None
    ctx = with_overrides(ctx, static, intent, PARAMS)
    out: list[_Item] = []
    for e in entries:
        eid = str(e.get("id", ""))
        chain, why = read_chain(static, intent, e)
        if chain is None:
            ctx.unknown(f"{RULE_ID}:link", f"{pat.SECTION}/{eid}: {why}")
            continue
        if chain.array is not None and chain.lattice is None:
            ctx.unknown(
                f"{RULE_ID}:array",
                f"{pat.SECTION}/{eid}: array {chain.array} is not an approved array with a lattice; "
                "the order is not checked",
            )
        keys = (group_key(f"{pat.SECTION}/{eid}"),)
        out.append(
            _Item(
                chain,
                ctx.limit_for("hop_ratio_max", PARAMS, keys),
                ctx.limit_for("backtrack_tol_mm", PARAMS, keys),
            )
        )
    return tuple(out)


# --------------------------------------------------------------------------- incremental state


@dataclass(frozen=True)
class EntryState(RuleState):
    """Cost per entry; a move recomputes the entries that hold a moved part. FLOW uses it too."""

    cost_of: Callable[[int, px.PoseGetter], float]
    row_entries: Mapping[int, tuple[int, ...]]
    poses: px.Poses
    costs: tuple[float, ...]
    weight: float

    @classmethod
    def of(
        cls,
        rows_per_entry: Sequence[Sequence[int]],
        cost_of: Callable[[int, px.PoseGetter], float],
        poses: px.Poses,
        weight: float,
    ) -> EntryState:
        rows: dict[int, set[int]] = {}
        for i, members in enumerate(rows_per_entry):
            for r in members:
                rows.setdefault(r, set()).add(i)
        return cls(
            cost_of,
            {r: tuple(sorted(s)) for r, s in rows.items()},
            poses,
            tuple(cost_of(i, poses.at) for i in range(len(rows_per_entry))),
            weight,
        )

    def _after(self, move: Move) -> tuple[dict[int, px.Pose], dict[int, float]]:
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        pose = px.overlay(self.poses, new)
        found: set[int] = set()
        for r in move.rows:
            found.update(self.row_entries.get(r, ()))
        return new, {i: self.cost_of(i, pose) for i in sorted(found)}

    def delta(self, move: Move) -> Delta:
        after = self._after(move)[1]
        return Delta(0, 0, self.weight * math.fsum(c - self.costs[i] for i, c in after.items()))

    def applied(self, move: Move) -> EntryState:
        new, after = self._after(move)
        costs = tuple(after.get(i, c) for i, c in enumerate(self.costs))
        return EntryState(self.cost_of, self.row_entries, self.poses.moved(new), costs, self.weight)


class ChainHop:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()
    invariants = frozenset({"translation", "rename", "local"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        items = _build(static, intent, ctx)
        if items is None:
            ctx.not_applicable("no approved layout_patterns entry of kind chain")
            return []
        poses = px.Poses.of(placement)
        out: list[Violation] = []
        for item in items:
            chain = item.chain
            for f in _findings(static, item, poses.at):
                link = chain.links[f.link]
                fa, fb = static.footprints[link.a], static.footprints[link.b]
                pb = poses.at(link.b)
                out.append(
                    Violation(
                        RULE_ID,
                        (fa.key, fb.key),
                        (fa.ref, fb.ref),
                        f"{chain.eid}|{f.link}|{fb.key}|{f.check}",
                        f.measured,
                        f.limit,
                        f.unit,
                        (pb[0], pb[1]),
                        cost=f.cost,
                        side=px.pair_side(poses.side[link.a], pb[3]),
                        extra={"entry": chain.eid, "check": f.check, "array": chain.array or ""},
                        limit_ref=item.ratio if f.check == "uniform" else None,
                    )
                )
        return out

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        items = _build(static, intent, ctx) or ()

        def cost_of(i: int, pose: px.PoseGetter) -> float:
            return math.fsum(f.cost for f in _findings(static, items[i], pose))

        rows = [(*it.chain.parts, it.chain.anchor) for it in items]
        return EntryState.of(rows, cost_of, px.Poses.of(placement), ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, EntryState)
        return state.delta(move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, EntryState)
        return state.applied(move)

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the checks of every link: ``uniform`` and, with a direction, ``backtrack``."""
        total = 0
        for item in _build(static, intent, ctx) or ():
            n = len(item.chain.links)
            directed = item.chain.lattice is not None or item.chain.axis is not None
            total += n * (int(n >= MIN_UNIFORM_HOPS) + int(directed))
        return total, len(violations)

    def hint(self, v: Violation) -> str:
        a, b = v.refs
        if v.extra.get("check") == "uniform":
            return (
                f"The chain hop {a} to {b} is {px.fmt_mm(v.measured)} mm, longer than "
                f"{px.fmt_mm(v.limit or 0)} mm; bring the two parts closer."
            )
        if v.unit == "count":
            return f"{b} is not on the site after {a}; put the chained parts in chain order."
        return f"{b} lies {px.fmt_mm(v.measured)} mm behind {a} along the chain axis."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        entry = str(v.extra.get("array") or v.extra.get("entry"))
        return [FixAction("apply_pattern", {"entry": entry})]


REGISTRY.register(ChainHop())
