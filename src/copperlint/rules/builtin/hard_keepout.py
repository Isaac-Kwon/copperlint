"""HARD-KEEPOUT: a footprint or its pads lie inside a board rule area that forbids them.

Board-level rule areas only. An area applies to a board side when its layer list holds that side's outer
copper layer (``*.Cu`` and ``F&B.Cu`` cover both). ``footprints`` forbidden checks the mount courtyard,
``pads`` forbidden checks pad boxes on every copper side the area covers. A footprint with pads and no
courtyard is checked through its stand-in courtyard (one box per pad, see ``stand_in_courtyard``); one with
neither is listed as unknown and not checked.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from copperlint.core.model import BoardStatic, Footprint, Placement, Routing, RuleArea
from copperlint.core.units import div_round, nm2_to_mm2, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Move,
    Param,
    Priority,
    RowFinding,
    RuleContext,
    RuleState,
    Side,
    Tier,
    Violation,
)
from copperlint.rules.builtin._courtyard import (
    Piece,
    ShapeCache,
    SideOverlap,
    groups_overlap,
    has_courtyard,
    is_stand_in,
    piece_of,
)
from copperlint.rules.registry import REGISTRY

FIX_MARGIN_NM = 1_000
_SIDE_NAME: tuple[Side, Side] = ("top", "bottom")
_NO_FLIP_ROLES = frozenset({"connector", "crystal"})


def area_sides(area: RuleArea) -> tuple[int, ...]:
    """Board sides whose outer copper layer the area covers. Inner-only areas cover none."""
    out: set[int] = set()
    for layer in area.layers:
        if layer in ("*.Cu", "F&B.Cu"):
            out.update((0, 1))
        elif layer == "F.Cu":
            out.add(0)
        elif layer == "B.Cu":
            out.add(1)
    return tuple(sorted(out))


@dataclass(frozen=True, slots=True)
class _Area:
    label: str
    piece: Piece
    sides: tuple[int, ...]
    fp_forbidden: bool
    pads_forbidden: bool
    name: str


@dataclass(frozen=True, slots=True)
class _Finding:
    area: int
    side: int
    kind: str  # "fp" or "pads"
    overlap: SideOverlap


def _labels(areas: tuple[RuleArea, ...]) -> list[str]:
    """Area name, else uuid, else its index; a name shared with another area gets the uuid or index added."""
    base: list[str] = []
    for k, a in enumerate(areas):
        base.append(a.name or a.uuid or f"area{k}")
    out: list[str] = []
    for k, a in enumerate(areas):
        if base.count(base[k]) > 1:
            out.append(f"{base[k]}@{a.uuid or k}")
        else:
            out.append(base[k])
    return out


def _areas(static: BoardStatic) -> tuple[_Area, ...]:
    labels = _labels(static.rule_areas)
    out: list[_Area] = []
    for lab, a in zip(labels, static.rule_areas, strict=True):
        fp_f, pads_f = "footprints" in a.forbids, "pads" in a.forbids
        sides = area_sides(a)
        if (fp_f or pads_f) and sides:
            out.append(_Area(lab, piece_of(a.polygon), sides, fp_f, pads_f, a.name))
    return tuple(out)


@dataclass(frozen=True)
class _State(RuleState):
    cache: ShapeCache
    areas: tuple[_Area, ...]
    boxes: NDArray[np.int64]
    terms: tuple[tuple[int, int], ...]


def _findings(
    cache: ShapeCache,
    areas: tuple[_Area, ...],
    boxes: NDArray[np.int64],
    i: int,
    pose: tuple[int, int, int, int],
) -> list[_Finding]:
    if not areas:
        return []
    x, y, rot, side = pose
    r = cache.reach(i)
    cand = np.flatnonzero(  # pyright: ignore[reportUnknownMemberType]
        (boxes[0] < x + r) & (boxes[2] > x - r) & (boxes[1] < y + r) & (boxes[3] > y - r)
    ).tolist()
    if not cand:
        return []
    fp = cache.static.footprints[i]
    placed = cache.place(i, x, y, rot, side)
    mount = placed.side(side)
    pads = cache.pads(i, x, y, rot, side) if fp.pads else []
    out: list[_Finding] = []
    for k in cand:
        a = areas[k]
        if _is_own_area(fp, a, mount):
            continue
        if a.fp_forbidden and mount and side in a.sides:
            o = groups_overlap(mount, [a.piece])
            if o.area > 0:
                out.append(_Finding(k, side, "fp", o))
        if a.pads_forbidden:
            for s in a.sides:
                group = [p for sides, p in pads if s in sides]
                if group:
                    o = groups_overlap(group, [a.piece])
                    if o.area > 0:
                        out.append(_Finding(k, s, "pads", o))
    return out


def _is_own_area(fp: Footprint, a: _Area, mount: tuple[Piece, ...]) -> bool:
    """A keepout named after the footprint and centred on its courtyard belongs to it (mounting holes)."""
    if not a.name or a.name != fp.ref:
        return False
    cx = (a.piece.x0 + a.piece.x1) // 2
    cy = (a.piece.y0 + a.piece.y1) // 2
    return any(p.x0 <= cx <= p.x1 and p.y0 <= cy <= p.y1 for p in mount)


class HardKeepout:
    id = "HARD-KEEPOUT"
    tier: Tier = "HARD"
    version = 2
    default_priority: Priority | None = None
    params: Mapping[str, Param] = {}
    needs: frozenset[str] = frozenset()

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        areas = _areas(static)
        boxes = np.empty((4, len(areas)), dtype=np.int64)
        for k, a in enumerate(areas):
            boxes[:, k] = (a.piece.x0, a.piece.y0, a.piece.x1, a.piece.y1)
        cache = ShapeCache(static, stand_in=True)
        xs, ys = placement.x.tolist(), placement.y.tolist()
        rots, sides = placement.rot.tolist(), placement.side.tolist()
        terms = tuple(
            _term(_findings(cache, areas, boxes, i, (xs[i], ys[i], rots[i], sides[i])))
            for i in range(len(static.footprints))
        )
        return _State(cache, areas, boxes, terms)

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        roles = _roles(ctx.facts)
        out: list[Violation] = []
        xs, ys = placement.x.tolist(), placement.y.tolist()
        rots, sides = placement.rot.tolist(), placement.side.tolist()
        for i, fp in enumerate(static.footprints):
            if not has_courtyard(fp) and not is_stand_in(fp):
                ctx.unknown(
                    "courtyard_missing",
                    f"{self.id}: no courtyard and no pads, footprint not checked against keepouts",
                    refs=(fp.ref,),
                    ids=(fp.key,),
                )
            if st.terms[i][0] == 0:
                continue
            for f in _findings(st.cache, st.areas, st.boxes, i, (xs[i], ys[i], rots[i], sides[i])):
                a = st.areas[f.area]
                disc = f"{a.label}/{_SIDE_NAME[f.side]}/{f.kind}"
                o = f.overlap
                at = (div_round(o.box[0] + o.box[2], 2), div_round(o.box[1] + o.box[3], 2))
                step = o.pen + FIX_MARGIN_NM
                # The overlap sign tells how the footprint moves out of the area.
                dx, dy = (o.sign * step, 0) if o.axis_x else (0, o.sign * step)
                forbidden = "footprints" if f.kind == "fp" else "pads"
                flip = a.sides == (f.side,) and roles.get(fp.key) not in _NO_FLIP_ROLES and f.kind == "fp"
                out.append(
                    Violation(
                        self.id,
                        (fp.key,),
                        (fp.ref,),
                        disc,
                        o.area,
                        0,
                        "mm2",
                        at,
                        magnitude=o.pen,
                        side=_SIDE_NAME[f.side],
                        extra={
                            "ref": fp.ref,
                            "area": a.name or a.label,
                            "forbidden": forbidden,
                            "dx": dx,
                            "dy": dy,
                            "flip": flip,
                            "side": _SIDE_NAME[f.side],
                            "allow_areas": (a.label, a.name),
                        },
                    )
                )
        return out

    def row_findings(self, state: RuleState, placement: Placement, rows: Collection[int]) -> list[RowFinding]:
        """``LocalRule``: a row's findings are decided by its own pose."""
        assert isinstance(state, _State)
        fps = state.cache.static.footprints
        out: list[RowFinding] = []
        for i in sorted(set(rows)):
            if state.terms[i][0] == 0:
                continue
            pose = (int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i]))
            for f in _findings(state.cache, state.areas, state.boxes, i, pose):
                out.append(RowFinding((i,), (fps[i].key,), f.overlap.pen))
        return out

    # ------------------------------------------------------------------ search face

    def _new(self, st: _State, move: Move) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True):
            out.append(_term(_findings(st.cache, st.areas, st.boxes, r, (x, y, rot, sd))))
        return out

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        if not state.areas:
            return Delta()
        count = mag = 0
        for r, (c, m) in zip(move.rows, self._new(state, move), strict=True):
            count += c - state.terms[r][0]
            mag += m - state.terms[r][1]
        return Delta(count, mag, 0.0)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        terms = list(state.terms)
        if state.areas:
            for r, t in zip(move.rows, self._new(state, move), strict=True):
                terms[r] = t
        return _State(state.cache, state.areas, state.boxes, tuple(terms))

    # ------------------------------------------------------------------ report text

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the parts with a courtyard or pads, checked against every keepout area."""
        checked = sum(1 for fp in static.footprints if has_courtyard(fp) or is_stand_in(fp))
        return checked, len({i for v in violations for i in v.ids})

    def hint(self, v: Violation) -> str:
        fix = v.extra
        if not fix:
            return f"{v.refs[0]} is inside a keepout; needs {nm_to_mm(v.magnitude or 0):g} mm to clear."
        return (
            f"{v.refs[0]} is inside keepout '{fix['area']}' ({fix['forbidden']} forbidden on {fix['side']}); "
            f"needs {nm_to_mm(v.magnitude or 0):g} mm to clear "
            f"(overlap {nm2_to_mm2(v.measured):g} mm²)."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        fix = v.extra
        if not fix:
            return []
        out = [
            FixAction(
                "move_out", {"ref": fix["ref"], "dx_mm": nm_to_mm(fix["dx"]), "dy_mm": nm_to_mm(fix["dy"])}
            )
        ]
        if fix["flip"]:
            out.append(FixAction("flip", {"ref": fix["ref"]}))
        out.append(FixAction("legalise", {"ref": fix["ref"]}))
        return out


def _term(findings: list[_Finding]) -> tuple[int, int]:
    return len(findings), sum(f.overlap.pen for f in findings)


def _roles(facts: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    comps: Any = facts.get("components") or []
    for c in comps:
        if isinstance(c, Mapping) and "id" in c and "role" in c:
            out[str(c["id"])] = str(c["role"])  # pyright: ignore[reportUnknownArgumentType]
    return out


REGISTRY.register(HardKeepout())
