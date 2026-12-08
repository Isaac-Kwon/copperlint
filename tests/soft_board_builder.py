"""Small synthetic boards, facts and a delta harness for the placement SOFT rule tests."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Net,
    Outline,
    Pad,
    PadKind,
    PadShape,
    Placement,
    Polygon,
    Routing,
    StackUp,
)
from copperlint.rules.base import Move, Rule, RuleContext, Violation

FIRST_DEFAULTS: dict[str, dict[str, Any]] = {
    "SIDE": {"double_sided_share": 2.0},
    "PROX-DECAP": {
        "max_distance_mm": 4.5,
        "max_distance_array_mm": 4.5,
        "max_distance_through_array_mm": 3.0,
    },
    "PROX-DECAP-HOME": {"homes": "netlist"},
}
"""Small synthetic boards hold few parts, so the double-sided test is switched off for them (a share above
1 is never reached); it has its own tests. PROX-DECAP runs with the limits of the frozen first implementation
(one same-side limit for every package, 3 mm through the board), so the comparison against it pins the
assignment, deltas and shaping that the grid-package limits did not change."""

MM = 1_000_000


def rect(hx: int, hy: int) -> Polygon:
    return Polygon(np.array([[-hx, -hy], [hx, -hy], [hx, hy], [-hx, hy]]))


@dataclass
class Part:
    ref: str
    pads: Sequence[tuple[str, int, int, str | None]] = ()
    """``(number, x, y, net)`` in the footprint frame."""
    at: tuple[int, int] = (0, 0)
    rot: int = 0
    side: int = 0
    half: tuple[int, int] | None = (MM // 2, MM // 2)
    height: int | None = None
    attrs: tuple[str, ...] = ()
    locked: bool = False
    extra: dict[str, Any] = field(default_factory=lambda: {})


def build(parts: Sequence[Part], outline_half: int = 100 * MM) -> tuple[BoardStatic, Placement, Routing]:
    ordered = sorted(enumerate(parts), key=lambda ip: ip[0])
    fps: list[Footprint] = []
    nets: set[str] = set()
    for i, p in ordered:
        pads = tuple(
            Pad(n, PadKind.SMD, PadShape.RECT, (x, y), 0, (300_000, 300_000), ("F.Cu",), net=net)
            for n, x, y, net in p.pads
        )
        nets.update(n for _, _, _, n in p.pads if n is not None)
        fps.append(
            Footprint(
                ref=p.ref,
                fp_uuid=f"9b0f3e11-0000-4000-8000-{i:012d}",
                lib_id="Resistor_SMD:R_0603",
                symbol_path=f"/5d1e7c2a-0000-4000-8000-{i:012d}",
                pads=pads,
                courtyard_mount=(rect(*p.half),) if p.half else (),
                height=p.height,
                attributes=tuple(sorted(p.attrs)),
            )
        )
    static = BoardStatic(tuple(fps), tuple(Net(n) for n in sorted(nets)), StackUp((), 1_600_000))
    placement = Placement(
        x=np.array([p.at[0] for p in parts], dtype=np.int64),
        y=np.array([p.at[1] for p in parts], dtype=np.int64),
        rot=np.array([p.rot for p in parts], dtype=np.int64),
        side=np.array([p.side for p in parts], dtype=np.int8),
        locked=np.array([p.locked for p in parts], dtype=np.bool_),
        outline=Outline(rect(outline_half, outline_half)),
    )
    return static, placement, Routing()


_GND = re.compile(r"GND", re.I)
_PWR = re.compile(r"^\+|^V(CC|DD|BUS|IN)", re.I)


def simple_facts(
    static: BoardStatic, components: Mapping[str, Mapping[str, Any]] | None = None
) -> dict[str, Any]:
    """Facts by net name only (ground / power are plane nets), enough for rule tests."""
    counts: dict[str, int] = {}
    for fp in static.footprints:
        for pad in fp.pads:
            if pad.net:
                counts[pad.net] = counts.get(pad.net, 0) + 1
    nets: list[dict[str, Any]] = []
    for n in static.nets:
        kind = "ground" if _GND.search(n.name) else "power" if _PWR.match(n.name) else "signal"
        if counts.get(n.name, 0) <= 1 and n.name.startswith("unconnected-"):
            kind = "no_connect"
        nets.append(
            {
                "name": n.name,
                "kind": kind,
                "plane_net": kind in ("ground", "power"),
                "pin_count": counts.get(n.name, 0),
            }
        )
    comps = [
        {
            "id": fp.key,
            "ref": fp.ref,
            "package_class": "unknown",
            "height_mm": None,
            "height_source": "none",
            **dict((components or {}).get(fp.key, {})),
        }
        for fp in static.footprints
    ]
    return {"schema": "copperlint/facts@0", "nets": nets, "components": comps}


def run(
    rule: Rule,
    static: BoardStatic,
    placement: Placement,
    routing: Routing | None = None,
    *,
    intent: Mapping[str, Any] | None = None,
    facts: Mapping[str, Any] | None = None,
    fab: Mapping[str, Any] | None = None,
    weight: float = 1.0,
    params: Mapping[str, Any] | None = None,
) -> tuple[list[Violation], RuleContext]:
    ctx = RuleContext(
        rule.id,
        weight,
        fab or {},
        facts=facts if facts is not None else simple_facts(static),
        params={**FIRST_DEFAULTS.get(rule.id, {}), **(params or {})},
    )
    vs = rule.violations(static, placement, routing or Routing(), intent or {}, ctx)
    return vs, ctx


def prepared(
    rule: Rule,
    static: BoardStatic,
    placement: Placement,
    *,
    intent: Mapping[str, Any] | None = None,
    facts: Mapping[str, Any] | None = None,
    fab: Mapping[str, Any] | None = None,
    weight: float = 1.0,
) -> Any:
    ctx = RuleContext(
        rule.id,
        weight,
        fab or {},
        facts=facts if facts is not None else simple_facts(static),
        params=FIRST_DEFAULTS.get(rule.id, {}),
    )
    return rule.prepare(static, placement, Routing(), intent or {}, ctx)


def full_cost(vs: Sequence[Violation], weight: float = 1.0) -> float:
    return math.fsum(weight * (v.cost or 0.0) for v in vs)


def move_of(
    placement: Placement,
    row: int,
    *,
    x: int | None = None,
    y: int | None = None,
    rot: int | None = None,
    side: int | None = None,
) -> Move:
    return Move(
        (row,),
        (int(placement.x[row]) if x is None else x,),
        (int(placement.y[row]) if y is None else y,),
        (int(placement.rot[row]) if rot is None else rot,),
        (int(placement.side[row]) if side is None else side,),
    )


def placed(placement: Placement, move: Move) -> Placement:
    out = placement
    for k, r in enumerate(move.rows):
        out = out.with_pose(r, x=move.x[k], y=move.y[k], rot=move.rot[k], side=move.side[k])  # type: ignore[arg-type]
    return out


def check_deltas(
    rule: Rule,
    static: BoardStatic,
    placement: Placement,
    moves: Sequence[Move],
    *,
    intent: Mapping[str, Any] | None = None,
    facts: Mapping[str, Any] | None = None,
    fab: Mapping[str, Any] | None = None,
    weight: float = 3.0,
) -> None:
    """Full evaluation after the moves minus before equals the sum of ``delta_cost``; apply tracks it."""
    facts = facts if facts is not None else simple_facts(static)
    state = prepared(rule, static, placement, intent=intent, facts=facts, fab=fab, weight=weight)
    before = full_cost(
        run(rule, static, placement, intent=intent, facts=facts, fab=fab, weight=weight)[0], weight
    )
    total = 0.0
    cur = placement
    for mv in moves:
        total += rule.delta_cost(state, mv).soft
        state = rule.apply(state, mv)
        cur = placed(cur, mv)
    after = full_cost(run(rule, static, cur, intent=intent, facts=facts, fab=fab, weight=weight)[0], weight)
    assert abs((after - before) - total) <= 1e-9 * max(1.0, abs(after), abs(before))
