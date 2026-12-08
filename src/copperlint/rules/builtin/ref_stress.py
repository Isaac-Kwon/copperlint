# ruff: noqa: E501
"""REF-STRESS: a voltage reference sits away from the mechanical stress and heat that shift its output.

Package stress (board flex at a mounting hole or a connector, soldering) and temperature gradients move the
output of a precision reference. Data sheets of stress-sensitive references (LTC6652) say where to put the
part (near a short edge or corner, with slots cut beside it) but give no distance, so this rule has no
distance default. Every distance is an input of the ``references`` entry (``min_edge_mm``, ``max_edge_mm``,
``min_hole_mm``, ``min_connector_mm``, ``min_heat_mm`` with ``heat_sources``) or an approved limit on the
entry; a kind with no distance is not judged. An entry that gives none is listed as an unknown asking for
review by hand (the stress and slot decision is the owner's), and slots are never judged.

* ``min_edge_mm`` / ``max_edge_mm``: nearest pad of the reference to the board outline (outer edge or cut-out);
* ``min_hole_mm``: nearest pad of the reference to a mounting hole (a mechanical part whose footprint is a
  mounting hole), measured to the hole part's pads or its origin;
* ``min_connector_mm``: nearest pad to a pad of any connector part;
* ``min_heat_mm``: nearest pad to a pad of any part in ``heat_sources``.

Distances are in the board plane (the stress path is the board, so the side does not matter). Entries with
``internal: true`` (a converter's own reference) are not judged: the converter's position is not the
reference's. Exact under placement moves (``delta_cost``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _pose_terms as pt
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._outline import OutlineIndex, nearest_on_rings, round_sqrt
from copperlint.rules.builtin._prox import as_list, as_map, fmt_mm, hypot_round, pad_centre
from copperlint.rules.builtin._soft_common import Pose, poses
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "REF-STRESS"
_KEYS: frozenset[KeyKind] = frozenset({"group"})
_NO_DEFAULT = (
    "required input, no default: the data sheet or the owner gives the distance (LTC6652 says to mount the "
    "reference near a short board edge or corner and cut slots, with no distance); not judged without it"
)


def _param(what: str, stricter: str) -> Param:
    return Param(
        0.0,
        "mm",
        f"{what}; {_NO_DEFAULT}",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower" if stricter == "lower" else "higher",
    )


PARAMS: Mapping[str, Param] = {
    "min_edge_mm": _param("smallest distance of the reference from the board edge", "higher"),
    "max_edge_mm": _param("largest distance of the reference from the board edge", "lower"),
    "min_hole_mm": _param("smallest distance of the reference from a mounting hole", "higher"),
    "min_connector_mm": _param("smallest distance of the reference from a connector", "higher"),
    "min_heat_mm": _param("smallest distance of the reference from a heat source", "higher"),
}
KINDS = ("min_edge_mm", "max_edge_mm", "min_hole_mm", "min_connector_mm", "min_heat_mm")
_MIN_UNIT = 1_000_000

Pt = tuple[int, int]


@dataclass(frozen=True, slots=True)
class _Item:
    eid: str
    row: int
    kind: str
    others: tuple[int, ...]
    """Rows the distance is measured to; empty for the board edge."""
    limit: int
    limit_ref: Limit
    index: OutlineIndex | None


def _anchors(static: BoardStatic, row: int, pose: Pose) -> list[Pt]:
    fp = static.footprints[row]
    pts = [pad_centre(fp, i, pose) for i in range(len(fp.pads))]
    return pts or [(pose[0], pose[1])]


def _edge(index: OutlineIndex, p: Pt) -> int:
    got = nearest_on_rings(p, index.rings)
    return round_sqrt(got[0]) if got is not None else 0


def _nearest(static: BoardStatic, it: _Item, pose: pt.PoseOf) -> tuple[int, int | None, Pt]:
    """``(distance nm, nearest other row or None for the edge, the reference point that is nearest)``."""
    mine = _anchors(static, it.row, pose[it.row])
    if it.index is not None:
        best = min(((_edge(it.index, p), p) for p in mine), key=lambda t: t[0])
        return best[0], None, best[1]
    best_d, best_row, best_p = -1, None, mine[0]
    for row in it.others:
        for q in _anchors(static, row, pose[row]):
            for p in mine:
                d = hypot_round(p[0] - q[0], p[1] - q[1])
                if best_d < 0 or d < best_d:
                    best_d, best_row, best_p = d, row, p
    return best_d, best_row, best_p


def _cost(it: _Item, d: int) -> float:
    if d < 0:
        return 0.0
    if it.kind == "max_edge_mm":
        return (d - it.limit) / max(it.limit, _MIN_UNIT) if d > it.limit else 0.0
    return (it.limit - d) / max(it.limit, _MIN_UNIT) if d < it.limit else 0.0


def _hole_rows(static: BoardStatic, roles: Mapping[str, str]) -> list[int]:
    return [
        i
        for i, fp in enumerate(static.footprints)
        if roles.get(fp.key) == "mechanical" and "mounting" in fp.lib_id.lower()
    ]


def _items(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext, record: bool
) -> list[_Item]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    roles = mx.roles_of(ctx.facts)
    index: OutlineIndex | None = None
    out: list[_Item] = []
    for r in mx.read_references(static, intent, ctx, RULE_ID):
        if r.internal:
            continue
        fp = static.footprints[r.row]
        gk: tuple[InstanceKey, ...] = (group_key(f"references/{r.id}"),)
        limits = {k: ctx.limit_for(k, PARAMS, gk) for k in KINDS}
        given = {k: v for k, v in limits.items() if v.layer != "default"}
        if not given:
            if record:
                ctx.unknown(
                    f"{RULE_ID}:manual",
                    f"references/{r.id}: mounting stress and heat are not judged: no distance is given "
                    "(edge, mounting hole, connector, heat source); review by hand",
                    (fp.ref,),
                    (fp.key,),
                )
            continue
        entry: Mapping[str, Any] = next(
            (e for e in approved(intent, "references") if str(e.get("id")) == r.id),
            dict[str, Any](),
        )
        for kind, lim in given.items():
            others: tuple[int, ...] = ()
            idx: OutlineIndex | None = None
            if kind.endswith("edge_mm"):
                if index is None:
                    index = OutlineIndex(placement.outline)
                idx = index
            elif kind == "min_hole_mm":
                others = tuple(_hole_rows(static, roles))
            elif kind == "min_connector_mm":
                others = tuple(
                    i
                    for i, f in enumerate(static.footprints)
                    if roles.get(f.key) == "connector" and i != r.row
                )
            else:
                rows = {
                    t
                    for tok in as_list(as_map(entry).get("heat_sources"))
                    if (t := resolve_token(static, intent, str(tok))) is not None and t != r.row
                }
                others = tuple(sorted(rows))
            if idx is None and not others:
                if record and kind in ("min_hole_mm", "min_heat_mm"):
                    why = "no mounting hole part" if kind == "min_hole_mm" else "no heat_sources"
                    ctx.unknown(
                        f"{RULE_ID}:no_target", f"references/{r.id}: {kind} given but {why}", (fp.ref,)
                    )
                continue
            out.append(_Item(r.id, r.row, kind, others, mm_to_nm(float(lim.value)), lim, idx))
    return out


def _terms(static: BoardStatic, items: list[_Item]) -> list[pt.GTerm]:
    out: list[pt.GTerm] = []
    for it in items:

        def measure(pose: pt.PoseOf, it: _Item = it) -> tuple[int, float]:
            d, _, _ = _nearest(static, it, pose)
            return max(d, 0), _cost(it, d)

        out.append(pt.GTerm(f"{it.eid}|{it.kind}", (it.row, *it.others), measure))
    return out


class RefStress:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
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
        refs = mx.read_references(static, intent, ctx, RULE_ID)
        if not any(not r.internal for r in refs):
            ctx.not_applicable("no approved references entry for a reference part in the intent")
            return []
        po = pt.PoseOf(poses(placement))
        out: list[Violation] = []
        for it in _items(static, placement, intent, ctx, record=True):
            d, other, p = _nearest(static, it, po)
            cost = _cost(it, d)
            if cost <= 0.0:
                continue
            fp = static.footprints[it.row]
            ids, names = [fp.key], [fp.ref]
            if other is not None:
                ids.append(static.footprints[other].key)
                names.append(static.footprints[other].ref)
            out.append(
                Violation(
                    RULE_ID,
                    tuple(ids),
                    tuple(names),
                    f"{it.eid}|{it.kind}",
                    d,
                    it.limit,
                    "mm",
                    p,
                    cost=cost,
                    side="bottom" if po[it.row][3] else "top",
                    extra={
                        "reference": it.eid,
                        "check": it.kind,
                        "other": names[1] if other is not None else "board edge",
                    },
                    limit_ref=it.limit_ref,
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
        return len(_items(static, placement, intent, ctx, record=False)), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        items = _items(static, placement, intent, ctx, record=False)
        return pt.make_state(static, placement, _terms(static, items), ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, pt.GState)
        return pt.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, pt.GState)
        return pt.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        want = {
            "min_edge_mm": "at least",
            "min_hole_mm": "at least",
            "min_connector_mm": "at least",
            "min_heat_mm": "at least",
            "max_edge_mm": "at most",
        }.get(str(e.get("check")), "within")
        return (
            f"reference {e.get('reference')} is {fmt_mm(v.measured)} mm from {e.get('other')}; the entry asks "
            f"for {want} {fmt_mm(v.limit or 0)} mm: move it, or cut slots as the data sheet shows."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(RefStress())
