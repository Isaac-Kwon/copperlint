"""PROX-PLANE-HOME: a support part whose nets are planes sits near an IC pin on one of those nets.

Wirelength skips plane nets, so a part connected only to planes (an LED with its resistor between two
rails, a pull resistor, a test point) is held by nothing and can end up anywhere. A part is judged when it is
not locked, is no IC, connector or mechanical part, and every netted pad is on a plane net, except for at most
one private two-pad net to a partner that is otherwise on planes too. Parts that PROX-DECAP / -HOME know the
IC of, and parts named by an approved anchor, group or layout pattern, belong to those and are left out. The
measure is the smallest pad-centre distance (through the board for opposite sides) from a plane pad of the
part to a pad of an IC on the same net. A part whose plane nets reach no IC is listed as unknown.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.intent.facts import classify_role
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
    Violation,
)
from copperlint.rules.builtin import _decap_home as dh
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._soft_common import PLANE_FREE_KINDS, Pose, fact_nets, net_pad_index, poses
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "PROX-PLANE-HOME"
_NOT_SUPPORT = frozenset({"ic", "connector", "mechanical"})
_PATTERN_KEYS = frozenset({"parts", "source", "stages"})

PARAMS: Mapping[str, Param] = {
    "max_distance_mm": Param(
        10.0,
        "mm",
        "(heuristic) a support part within a short trace of the IC it serves; no corpus statistic yet",
        minimum=0.001,
        keys=frozenset({"part"}),
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class Candidate:
    row: int
    pads: tuple[tuple[int, str], ...]
    """``(pad index, net)`` of the pads on plane nets."""


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [s for item in px.as_list(value) for s in _strings(item)]


def _pattern_tokens(value: object) -> list[str]:
    """Component tokens anywhere inside a layout pattern entry."""
    out: list[str] = []
    for key, item in px.as_map(value).items():
        if key in _PATTERN_KEYS:
            out += _strings(item)
        for child in [item, *px.as_list(item)]:
            out += _pattern_tokens(child)
    return out


def _intent_owned(static: BoardStatic, intent: Mapping[str, Any]) -> set[int]:
    """Rows named by an approved anchor, group or layout pattern entry."""
    tokens = [str(e.get("component", "")) for e in approved(intent, "anchors")]
    for e in approved(intent, "groups"):
        tokens += _strings(e.get("components")) + _strings(e.get("lead"))
    for e in approved(intent, "layout_patterns"):
        tokens += _pattern_tokens(e)
    return {row for t in tokens if (row := resolve_token(static, intent, t)) is not None}


def _roles(static: BoardStatic, facts: Mapping[str, Any]) -> list[str]:
    known = mx.roles_of(facts)
    return [known.get(fp.key) or classify_role(fp) or "unknown" for fp in static.footprints]


def candidates(
    static: BoardStatic, intent: Mapping[str, Any], facts: Mapping[str, Any], locked: Sequence[bool]
) -> tuple[list[Candidate], dict[str, list[tuple[int, int]]]]:
    """The support parts in row order, and per plane net the ``(row, pad index)`` of the IC pads on it.
    Decided by netlist, facts and intent only, never by the placement."""
    nets = fact_nets(facts)
    roles = _roles(static, facts)
    pads = net_pad_index(static)

    def plane(net: str) -> bool:
        info = nets.get(net)
        return info is not None and bool(info["plane_net"]) and str(info["kind"]) in PLANE_FREE_KINDS

    def split(row: int) -> tuple[list[tuple[int, str]], set[str]]:
        on_plane: list[tuple[int, str]] = []
        other: set[str] = set()
        for i, pad in enumerate(static.footprints[row].pads):
            if pad.net is None or str(nets.get(pad.net, {}).get("kind")) == "no_connect":
                continue
            if plane(pad.net):
                on_plane.append((i, pad.net))
            else:
                other.add(pad.net)
        return on_plane, other

    def support(row: int) -> bool:
        on_plane, other = split(row)
        if not on_plane or len(other) > 1:
            return False
        if not other:
            return True
        net = next(iter(other))
        rows = {r for r, _ in pads[net]}
        if len(pads[net]) != 2 or len(rows) != 2 or row not in rows:
            return False
        partner = next(r for r in rows if r != row)
        p_plane, p_other = split(partner)
        return bool(p_plane) and p_other == {net} and roles[partner] not in _NOT_SUPPORT

    homes, _, _ = dh.derive_homes(static, intent, facts, netlist=True)
    taken = {h.cap for h in homes} | _intent_owned(static, intent)
    out = [
        Candidate(row, tuple(split(row)[0]))
        for row in range(len(static.footprints))
        if not locked[row] and row not in taken and roles[row] not in _NOT_SUPPORT and support(row)
    ]
    wanted = {net for c in out for _, net in c.pads}
    targets = {
        net: found for net in sorted(wanted) if (found := [(r, i) for r, i in pads[net] if roles[r] == "ic"])
    }
    return out, targets


def home_pads(
    static: BoardStatic, intent: Mapping[str, Any], facts: Mapping[str, Any], locked: Sequence[bool]
) -> list[tuple[int, int, int, int]]:
    """``(row, pad, ic row, ic pad)`` per candidate: where the placer starts it. The IC on the part's own
    sheet, else the one with most pads on its non-ground plane net; ties by reference."""
    fps = static.footprints
    kinds = px.facts_nets(facts)
    found, targets = candidates(static, intent, facts, locked)
    out: list[tuple[int, int, int, int]] = []
    for c in found:
        reach = [(i, net) for i, net in c.pads if net in targets]
        if not reach:
            continue
        reach.sort(key=lambda p: (kinds.get(p[1]) == "ground", p[1], p[0]))
        supply = [p for p in reach if kinds.get(p[1]) != "ground"] or reach
        count: dict[int, int] = {}
        for net in {net for _, net in supply}:
            for r, _ in targets[net]:
                count[r] = count.get(r, 0) + 1
        ics = {r for _, net in reach for r, _ in targets[net]}
        mine = dh.sheet_of(fps[c.row])
        same = [r for r in ics if mine is not None and dh.sheet_of(fps[r]) == mine]
        ic = min(same or ics, key=lambda r: (-count.get(r, 0), fps[r].ref, r))
        pad, net = next(p for p in reach if any(r == ic for r, _ in targets[p[1]]))
        ic_pad = min((i for r, i in targets[net] if r == ic), key=lambda i: (fps[ic].pads[i].number, i))
        out.append((c.row, pad, ic, ic_pad))
    return out


@dataclass(frozen=True, slots=True)
class _Term:
    row: int
    pairs: tuple[tuple[int, int, int], ...]
    """``(own pad, ic row, ic pad)`` for every pad pair on a shared plane net."""
    nets: str
    limit: int
    limit_ref: Limit


@dataclass(frozen=True)
class _State(RuleState):
    static: BoardStatic
    terms: tuple[_Term, ...]
    by_row: Mapping[int, tuple[int, ...]]
    pose: tuple[Pose, ...]
    dist: tuple[int, ...]
    weight: float


def _nearest(static: BoardStatic, t: _Term, pose: Mapping[int, Pose] | Sequence[Pose]) -> tuple[int, int]:
    """``(distance, index into t.pairs)``. The pairs are sorted by (IC key, pin), so the first of equal
    distances wins, whatever the references are called."""
    fps = static.footprints
    thickness = static.stackup.board_thickness
    own = pose[t.row]
    centres: dict[int, tuple[int, int]] = {}
    best = (0, -1)
    for k, (pad, ic, ic_pad) in enumerate(t.pairs):
        p = centres.get(pad)
        if p is None:
            p = centres[pad] = px.pad_centre(fps[t.row], pad, own)
        q = pose[ic]
        d = px.pad_distance(p, own[3], px.pad_centre(fps[ic], ic_pad, q), q[3], thickness)
        if best[1] < 0 or d < best[0]:
            best = (d, k)
    return best


def _terms(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[_Term], int]:
    """One term per candidate with an IC in reach of its nets, and the number without one."""
    rctx = with_overrides(ctx, static, intent, PARAMS)
    fps = static.footprints
    found, targets = candidates(static, intent, ctx.facts, placement.locked.tolist())
    terms: list[_Term] = []
    orphans = 0
    for c in found:
        pairs = [(pad, r, i) for pad, net in c.pads for r, i in targets.get(net, ())]
        if not pairs:
            orphans += 1
            continue
        pairs.sort(key=lambda p: (fps[p[1]].key, fps[p[1]].pads[p[2]].number, p[1], p[2], p[0]))
        ref = rctx.limit_for("max_distance_mm", PARAMS, (part_key(fps[c.row]),))
        nets = "/".join(sorted({net for _, net in c.pads}))
        terms.append(_Term(c.row, tuple(pairs), nets, mm_to_nm(float(ref.value)), ref))
    return terms, orphans


def _after(state: _State, move: Move) -> tuple[dict[int, Pose], dict[int, int]]:
    new: dict[int, Pose] = {
        r: (move.x[k], move.y[k], move.rot[k], move.side[k]) for k, r in enumerate(move.rows)
    }
    touched = sorted({i for r in move.rows for i in state.by_row.get(r, ())})
    if not touched:
        return new, {}

    class _Poses(dict[int, Pose]):
        def __missing__(self, row: int) -> Pose:
            return state.pose[row]

    pose = _Poses(new)
    return new, {i: _nearest(state.static, state.terms[i], pose)[0] for i in touched}


class ProxPlaneHome:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        terms, orphans = _terms(static, placement, intent, ctx)
        if orphans:
            ctx.unknown("plane_home", f"{orphans} parts on plane nets with no IC")
        if not terms:
            ctx.not_applicable("no part on plane nets only shares a net with an IC")
            return []
        fps = static.footprints
        pose = poses(placement)
        out: list[Violation] = []
        for t in terms:
            d, k = _nearest(static, t, pose)
            if d <= t.limit:
                continue
            pad, ic, ic_pad = t.pairs[k]
            own_fp, ic_fp = fps[t.row], fps[ic]
            pin = px.pin_token(ic_fp, ic_pad)
            net = own_fp.pads[pad].net
            assert net is not None
            out.append(
                Violation(
                    RULE_ID,
                    (own_fp.key, ic_fp.key),
                    (own_fp.ref, ic_fp.ref),
                    f"part:{own_fp.key}",
                    d,
                    t.limit,
                    "mm",
                    px.pad_centre(own_fp, pad, pose[t.row]),
                    cost=px.excess_cost(d, t.limit),
                    side=px.pair_side(pose[t.row][3], pose[ic][3]),
                    nets=(net,),
                    pins=(px.pin_token(own_fp, pad), pin),
                    extra={"part": own_fp.ref, "home": ic_fp.ref, "pin": pin, "net": t.nets},
                    limit_ref=t.limit_ref,
                )
            )
        return out

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the candidates with an IC on one of their plane nets."""
        return len(_terms(static, placement, intent, ctx)[0]), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        terms, _ = _terms(static, placement, intent, ctx)
        by_row: dict[int, set[int]] = {}
        for i, t in enumerate(terms):
            for r in (t.row, *(ic for _, ic, _ in t.pairs)):
                by_row.setdefault(r, set()).add(i)
        pose = poses(placement)
        return _State(
            static,
            tuple(terms),
            {r: tuple(sorted(v)) for r, v in by_row.items()},
            pose,
            tuple(_nearest(static, t, pose)[0] for t in terms),
            ctx.weight,
        )

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        _, after = _after(state, move)
        old = math.fsum(px.excess_cost(state.dist[i], state.terms[i].limit) for i in after)
        new = math.fsum(px.excess_cost(d, state.terms[i].limit) for i, d in after.items())
        return Delta(0, 0, state.weight * (new - old))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        new, after = _after(state, move)
        pose = list(state.pose)
        for r, p in new.items():
            pose[r] = p
        dist = tuple(after.get(i, d) for i, d in enumerate(state.dist))
        return _State(state.static, state.terms, state.by_row, tuple(pose), dist, state.weight)

    def shaping(self, state: RuleState, move: Move) -> float:
        assert isinstance(state, _State)
        _, after = _after(state, move)
        return state.weight * math.fsum(
            px.shaping_term(d, state.terms[i].limit, px.EPSILON)
            - px.shaping_term(state.dist[i], state.terms[i].limit, px.EPSILON)
            for i, d in after.items()
        )

    def shaping_total(self, state: RuleState) -> float:
        assert isinstance(state, _State)
        return state.weight * math.fsum(
            px.shaping_term(d, t.limit, px.EPSILON) for t, d in zip(state.terms, state.dist, strict=True)
        )

    def hint(self, v: Violation) -> str:
        e = px.as_map(v.extra)
        return (
            f"{e.get('part')} is {v.measured / 1e6:.1f} mm from the nearest pin on {e.get('net')} "
            f"({e.get('pin')}); keep it within {(v.limit or 0) / 1e6:g} mm."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = px.as_map(v.extra)
        ref, pin = px.split_pin(str(e.get("pin", "")))
        return [px.place_adjacent(str(e.get("part")), ref, pin)]


REGISTRY.register(ProxPlaneHome())
