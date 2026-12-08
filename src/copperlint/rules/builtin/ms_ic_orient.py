# ruff: noqa: E501
"""MS-IC-ORIENT: a converter is turned so that its analog pins face the analog region and its digital pins
the digital region.

For every approved ``data_converters`` entry with analog pins (``analog_pins`` and ``reference_pins``) and
digital pins (``digital_pins`` and ``clock_pins``), and approved ``partitions`` of kind ``analog`` and
``digital``, the rule compares two directions:

* the pin axis ``u``: from the centre of the digital pad centres to the centre of the analog pad centres;
* the region axis ``w``: from the digital region's centre to the analog region's centre. A region's centre
  is the mean of the origins of its partition's components, the converter and the partition's boundary
  components left out. Both regions must be declared: with only one, the converter's own position would
  stand in for the other and the angle would depend on where the converter happens to sit, so the entry is
  not judged.

The finding is the angle between ``u`` and ``w`` when it is larger than ``max_angle_deg``. Axes shorter than
``min_separation_mm`` (pins or regions that do not separate) are not judged and listed as an unknown.

Placement-dependent: ``delta_cost`` is exact; moving the converter, or any component of the two partitions,
changes the angle.

Source: the placement is the ADI MT-031 practice (a converter straddling the analog / digital boundary,
analog pins toward the analog section); the 45 degree limit and the 2 mm separation are heuristics.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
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
from copperlint.rules.builtin._prox import as_list, as_map, pad_centre
from copperlint.rules.builtin._soft_common import Pose, poses
from copperlint.rules.params import group_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "MS-IC-ORIENT"
_KEYS: frozenset[KeyKind] = frozenset({"part", "group"})
PARAMS: Mapping[str, Param] = {
    "max_angle_deg": Param(
        45.0,
        "deg",
        "(heuristic) largest angle between the converter's analog-to-digital pin axis and the axis between "
        "the analog and digital regions; ADI MT-031 gives the practice (analog pins toward the analog section), "
        "no angle",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_separation_mm": Param(
        2.0,
        "mm",
        "(heuristic) pin centres or region centres closer than this do not define an axis; not judged",
        minimum=0.0,
    ),
}

Pt = tuple[int, int]


@dataclass(frozen=True, slots=True)
class _Item:
    cid: str
    row: int
    analog_pads: tuple[int, ...]
    digital_pads: tuple[int, ...]
    a_rows: tuple[int, ...]
    d_rows: tuple[int, ...]
    limit_mdeg: int
    min_sep: int
    limit_ref: Any
    keys: tuple[InstanceKey, ...]


def _mean(points: Sequence[Pt]) -> Pt:
    n = len(points)
    return (sum(p[0] for p in points) // n, sum(p[1] for p in points) // n)


def _angle_mdeg(u: Pt, w: Pt) -> int:
    cross = u[0] * w[1] - u[1] * w[0]
    dot = u[0] * w[0] + u[1] * w[1]
    return round(math.degrees(math.atan2(abs(cross), dot)) * 1000)


def _norm(v: Pt) -> int:
    return math.isqrt(v[0] * v[0] + v[1] * v[1])


def _measure(static: BoardStatic, it: _Item, pose: pt.PoseOf) -> tuple[int, int, int]:
    """``(angle in mdeg or -1 when no axis, |u|, |w|)`` at the given poses."""
    fp = static.footprints[it.row]
    p: Pose = pose[it.row]
    a = _mean([pad_centre(fp, i, p) for i in it.analog_pads])
    d = _mean([pad_centre(fp, i, p) for i in it.digital_pads])
    own: Pt = (p[0], p[1])
    ca = _mean([(pose[r][0], pose[r][1]) for r in it.a_rows]) if it.a_rows else own
    cd = _mean([(pose[r][0], pose[r][1]) for r in it.d_rows]) if it.d_rows else own
    u = (a[0] - d[0], a[1] - d[1])
    w = (ca[0] - cd[0], ca[1] - cd[1])
    nu, nw = _norm(u), _norm(w)
    if nu < it.min_sep or nw < it.min_sep:
        return -1, nu, nw
    return _angle_mdeg(u, w), nu, nw


def _cost(angle: int, limit: int) -> float:
    return (angle - limit) / limit if angle > limit > 0 else (1.0 if angle > limit else 0.0)


def _items(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[_Item]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    rows: dict[str, set[int]] = {"analog": set(), "digital": set()}
    boundary: set[int] = set()
    for e in approved(intent, "partitions"):
        kind = e.get("kind")
        for tok in as_list(e.get("boundary_components")):
            r = resolve_token(static, intent, str(tok))
            if r is not None:
                boundary.add(r)
        if kind in rows:
            for tok in as_list(e.get("components")):
                r = resolve_token(static, intent, str(tok))
                if r is not None:
                    rows[str(kind)].add(r)
    out: list[_Item] = []
    min_sep = round(float(ctx.param("min_separation_mm", PARAMS)) * 1_000_000)
    for c in mx.read_converters(static, intent, ctx, RULE_ID):
        analog = sorted({r.pad for r in (*c.analog, *c.reference) if r.fp == c.row})
        digital = sorted({r.pad for r in (*c.digital, *c.clock) if r.fp == c.row})
        a_rows = tuple(sorted(rows["analog"] - boundary - {c.row}))
        d_rows = tuple(sorted(rows["digital"] - boundary - {c.row}))
        if not analog or not digital or not (a_rows and d_rows):
            continue
        fp = static.footprints[c.row]
        keys = (part_key(fp), group_key(f"data_converters/{c.id}"))
        lim = ctx.limit_for("max_angle_deg", PARAMS, keys)
        out.append(
            _Item(
                c.id,
                c.row,
                tuple(analog),
                tuple(digital),
                a_rows,
                d_rows,
                round(float(lim.value) * 1000),
                min_sep,
                lim,
                keys,
            )
        )
    return out


def _terms(static: BoardStatic, items: list[_Item]) -> list[pt.GTerm]:
    out: list[pt.GTerm] = []
    for it in items:

        def measure(pose: pt.PoseOf, it: _Item = it) -> tuple[int, float]:
            angle, _, _ = _measure(static, it, pose)
            return (max(angle, 0), _cost(angle, it.limit_mdeg) if angle >= 0 else 0.0)

        out.append(pt.GTerm(it.cid, (it.row, *it.a_rows, *it.d_rows), measure))
    return out


class MsIcOrient:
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
        items = _items(static, intent, ctx)
        if not items:
            ctx.not_applicable(
                "needs an approved data_converters entry with analog and digital pins and approved "
                "analog and digital partitions with components"
            )
            return []
        po = pt.PoseOf(poses(placement))
        out: list[Violation] = []
        for it in items:
            angle, nu, nw = _measure(static, it, po)
            fp = static.footprints[it.row]
            if angle < 0:
                ctx.unknown(
                    f"{RULE_ID}:no_axis",
                    f"{fp.ref}: pin axis {nu / 1e6:.2f} mm or region axis {nw / 1e6:.2f} mm is under "
                    f"{it.min_sep / 1e6:.2f} mm",
                    (fp.ref,),
                    (fp.key,),
                )
                continue
            if angle <= it.limit_mdeg:
                continue
            x, y, _, side = po[it.row]
            out.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    it.cid,
                    angle,
                    it.limit_mdeg,
                    "deg",
                    (x, y),
                    cost=_cost(angle, it.limit_mdeg),
                    side="bottom" if side else "top",
                    extra={"converter": it.cid, "angle_mdeg": angle},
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
        return len(_items(static, intent, ctx)), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return pt.make_state(static, placement, _terms(static, _items(static, intent, ctx)), ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, pt.GState)
        return pt.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, pt.GState)
        return pt.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        return (
            f"converter {e.get('converter')}: its analog-pin side points {v.measured / 1000:.0f} degrees away "
            f"from the analog region (limit {(v.limit or 0) / 1000:.0f}): rotate or flip it."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("rotate", {"ref": v.refs[0]})] if v.refs else []


REGISTRY.register(MsIcOrient())
