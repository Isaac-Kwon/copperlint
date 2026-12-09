"""Synthetic boards and checks shared by the HARD rule tests (importable by name, see conftest)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
    RuleArea,
    StackUp,
)
from copperlint.rules.base import Move, Rule, RuleContext, Violation

MM = 1_000_000

FIRST_DEFAULTS: dict[str, dict[str, Any]] = {"HARD-OVERLAP": {"min_penetration_mm": 0.0}}
"""Hand-checkable limit tests count any positive overlap; the tuned corpus default has its own tests."""


def rect(x0: int, y0: int, x1: int, y1: int) -> Polygon:
    return Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.int64))


def centred(w: int, h: int | None = None) -> Polygon:
    h = w if h is None else h
    return rect(-w // 2, -h // 2, w // 2, h // 2)


@dataclass
class Part:
    """One footprint: courtyard size (None = no courtyard), optional extra shapes, pose."""

    ref: str
    w: int = MM
    h: int | None = None
    x: int = 0
    y: int = 0
    rot: int = 0
    side: int = 0
    locked: bool = False
    mount: tuple[Polygon, ...] | None = None
    opposite: tuple[Polygon, ...] = ()
    pads: tuple[Pad, ...] = ()
    no_courtyard: bool = False


def smd_pad(number: str, x: int, y: int, w: int = 400_000, h: int = 400_000, layer: str = "F.Cu") -> Pad:
    return Pad(number, PadKind.SMD, PadShape.RECT, (x, y), 0, (w, h), (layer,))


def tht_pad(number: str, x: int, y: int, d: int = 800_000) -> Pad:
    return Pad(number, PadKind.THT, PadShape.CIRCLE, (x, y), 0, (d, d), ("*.Cu",), drill=(d // 2, d // 2))


def _stable_uuid(ref: str) -> str:
    return f"9b0f3e11-0000-4000-8000-{hashlib.sha1(ref.encode()).hexdigest()[:12]}"


def build(
    parts: Sequence[Part],
    outline: Outline | None = None,
    areas: Sequence[RuleArea] = (),
    origin: tuple[int, int] = (0, 0),
) -> tuple[BoardStatic, Placement, Routing]:
    """Footprints are sorted by key; ``Placement`` rows follow."""
    pairs: list[tuple[Footprint, Part]] = []
    for p in parts:
        if p.no_courtyard:
            mount: tuple[Polygon, ...] = ()
        else:
            mount = p.mount if p.mount is not None else (centred(p.w, p.h),)
        fp = Footprint(
            ref=p.ref,
            fp_uuid=_stable_uuid(p.ref),
            lib_id="Test:Part",
            pads=p.pads,
            courtyard_mount=mount,
            courtyard_opposite=p.opposite,
        )
        pairs.append((fp, p))
    pairs.sort(key=lambda t: t[0].key)
    static = BoardStatic(
        tuple(f for f, _ in pairs),
        tuple(
            Net(n) for n in sorted({"N", *(pd.net for f, _ in pairs for pd in f.pads if pd.net is not None)})
        ),
        StackUp((), 1_600_000),
        tuple(areas),
        origin,
    )
    ordered = [p for _, p in pairs]
    placement = Placement(
        x=np.array([p.x for p in ordered], dtype=np.int64),
        y=np.array([p.y for p in ordered], dtype=np.int64),
        rot=np.array([p.rot for p in ordered], dtype=np.int64),
        side=np.array([p.side for p in ordered], dtype=np.int8),
        locked=np.array([p.locked for p in ordered], dtype=np.bool_),
        outline=outline if outline is not None else Outline(rect(-50 * MM, -50 * MM, 50 * MM, 50 * MM)),
    )
    return static, placement, Routing()


def row(static: BoardStatic, ref: str) -> int:
    return next(i for i, fp in enumerate(static.footprints) if fp.ref == ref)


def run(
    rule: Rule,
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any] | None = None,
    facts: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> tuple[list[Violation], RuleContext]:
    ctx = RuleContext(
        rule.id, 0.0, {}, facts=facts or {}, params={**FIRST_DEFAULTS.get(rule.id, {}), **(params or {})}
    )
    vs = rule.violations(static, placement, Routing(), intent or {}, ctx)
    return vs, ctx


def moved(placement: Placement, i: int, **kw: int) -> Placement:
    return placement.with_pose(i, **kw)  # type: ignore[arg-type]


def move_of(
    placement: Placement, i: int, x: int, y: int, rot: int | None = None, side: int | None = None
) -> Move:
    return Move(
        (i,),
        (x,),
        (y,),
        (int(placement.rot[i]) if rot is None else rot,),
        (int(placement.side[i]) if side is None else side,),
    )


def totals(vs: Sequence[Violation]) -> tuple[int, int]:
    return len(vs), sum(v.magnitude or 0 for v in vs)


def pose_after(placement: Placement, move: Move) -> Placement:
    out = placement
    for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True):
        out = out.with_pose(r, x=x, y=y, rot=rot, side=sd)  # type: ignore[arg-type]
    return out
