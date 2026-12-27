"""HARD-ANCHOR: an anchored part is off its edge, position, rotation or side.

Each approved anchor entry gives up to four independent checks (``pos``, ``edge``, ``rot``, ``side``), each
its own violation with the discriminator ``<entry id>/<check>``. Positions in an entry are KiCad board
coordinates in mm (file frame, y down); they are converted with the board origin. The ``edge`` check uses the
mount-side courtyard, so a part without one is listed as unknown for that check.

In an entry with both ``edge`` and ``at_mm``, ``edge`` sets the coordinate across the edge and ``at_mm`` only
the one along it (x for N / S, y for E / W): ``pos`` measures the along-edge distance of the origin. The
courtyard meets the edge line itself, reaches ``overhang_mm`` past it or stops ``inset_mm`` short of it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any

from copperlint.core.geometry import Q30, dist, sincos_q30
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import (
    FULL_TURN_MDEG,
    deg_to_mdeg,
    div_round,
    mdeg_to_deg,
    mm_to_nm,
    nm_to_mm,
)
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Side,
    Tier,
    Unit,
    Violation,
)
from copperlint.rules.builtin._courtyard import Piece, ShapeCache, group_box
from copperlint.rules.builtin._intent import approved, edge_overhang, resolve_token
from copperlint.rules.builtin._outline import round_sqrt
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.registry import REGISTRY

Pose = tuple[int, int, int, int]
_EDGES = ("N", "E", "S", "W")


@dataclass(frozen=True, slots=True)
class Anchor:
    entry: str
    token: str
    row: int | None
    at: tuple[int, int] | None  # board-local nm
    edge: str | None
    overhang: int  # nm past the edge; negative = that far inside it (``inset_mm``)
    rot: int | None  # mdeg
    side: int | None
    tol: int | None  # nm; None = rule default
    rot_deg: float | None
    side_name: str | None
    rot_tol: int | None = None  # mdeg; None = rule default
    tol_ref: Limit | None = None
    rot_ref: Limit | None = None


@dataclass(frozen=True, slots=True)
class _Result:
    check: str
    measured: int
    limit: int
    unit: Unit
    at: tuple[int, int]
    magnitude: int


def _number(x: Any) -> float | int | None:
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def parse_anchors(static: BoardStatic, intent: Mapping[str, Any]) -> list[Anchor]:
    """Approved anchor entries in file order; ``row`` is ``None`` when the component does not resolve."""
    ox, oy = static.origin
    out: list[Anchor] = []
    for e in approved(intent, "anchors"):
        token = e.get("component")
        if not isinstance(token, str):
            continue
        at_raw: Any = e.get("at_mm")
        at: tuple[int, int] | None = None
        if isinstance(at_raw, (list, tuple)) and len(at_raw) == 2:  # pyright: ignore[reportUnknownArgumentType]
            x, y = _number(at_raw[0]), _number(at_raw[1])  # pyright: ignore[reportUnknownArgumentType]
            if x is not None and y is not None:
                at = (mm_to_nm(x) - ox, mm_to_nm(y) - oy)
        edge = e.get("edge") if e.get("edge") in _EDGES else None
        rot = _number(e.get("rot_deg"))
        tol = _number(e.get("tolerance_mm"))
        side_name = e.get("side") if e.get("side") in ("top", "bottom") else None
        out.append(
            Anchor(
                entry=str(e.get("id", "")),
                token=token,
                row=resolve_token(static, intent, token),
                at=at,
                edge=edge,
                overhang=edge_overhang(e),
                rot=deg_to_mdeg(rot) if rot is not None else None,
                side=None if side_name is None else (0 if side_name == "top" else 1),
                tol=mm_to_nm(tol) if tol is not None else None,
                rot_deg=float(rot) if rot is not None else None,
                side_name=side_name,
            )
        )
    return out


def edge_offset(a: Anchor, mount_box: Sequence[int], outline_box: tuple[int, int, int, int]) -> int:
    """The shift across the anchor's edge (y for N / S, x for E / W) that puts the mount-side courtyard box
    on the edge line with the anchor's overhang or inset. The rule and the placer both use it."""
    k = "WNES".index(a.edge or "")
    target = outline_box[k] - a.overhang if k < 2 else outline_box[k] + a.overhang
    return target - mount_box[k]


def resolve_limits(
    static: BoardStatic, anchors: Sequence[Anchor], ctx: RuleContext, params: Mapping[str, Param]
) -> list[Anchor]:
    """The anchors with their position and rotation tolerances read through ``ctx.limit_for``
    (per part: an approved ``limits`` entry or the anchor's own ``tolerance_mm``, else the board value)."""
    out: list[Anchor] = []
    for a in anchors:
        if a.row is None:
            out.append(a)
            continue
        keys = (part_key(static.footprints[a.row]),)
        tol = ctx.limit_for("tolerance_mm", params, keys)
        rot = ctx.limit_for("rot_tol_mdeg", params, keys)
        out.append(
            replace(a, tol=mm_to_nm(float(tol.value)), rot_tol=int(rot.value), tol_ref=tol, rot_ref=rot)
        )
    return out


def _radius(cache: ShapeCache, i: int, pose: Pose) -> int:
    """Half the diagonal of the part's courtyard box, else of its pad boxes; 0 when it has neither."""
    x, y, rot, side = pose
    placed = cache.place(i, x, y, rot, side)
    box = group_box(placed.both)
    if box is None:
        pads: list[Piece] = [p for _, p in cache.pads(i, x, y, rot, side)]
        box = group_box(pads)
    if box is None:
        return 0
    return div_round(dist((box[0], box[1]), (box[2], box[3])), 2)


def _chord(radius: int, phi: int) -> int:
    """``2 R sin(phi / 2)`` for ``phi`` in millidegrees, exact up to one rounding."""
    if radius == 0 or phi <= 0:
        return 0
    c = sincos_q30(phi)[1]
    return round_sqrt(Fraction(2 * radius * radius * (Q30 - c), Q30))


def check_anchor(
    a: Anchor,
    cache: ShapeCache,
    pose: Pose,
    outline_box: tuple[int, int, int, int],
    tol_default: int,
    rot_tol: int,
) -> list[_Result]:
    assert a.row is not None
    i = a.row
    x, y, rot, side = pose
    tol = a.tol if a.tol is not None else tol_default
    rot_tol = a.rot_tol if a.rot_tol is not None else rot_tol
    out: list[_Result] = []
    if a.at is not None:
        # with an edge, the position fixes the along-edge coordinate only
        at = a.at
        if a.edge is not None:
            at = (a.at[0], y) if a.edge in ("N", "S") else (x, a.at[1])
        dx, dy = x - at[0], y - at[1]
        if dx * dx + dy * dy > tol * tol:
            d = dist((x, y), at)
            if d > tol:
                out.append(_Result("pos", d, tol, "mm", at, d - tol))
    if a.edge is not None:
        box = group_box(cache.place(i, x, y, rot, side).side(side))
        if box is not None:
            ex0, ey0, ex1, ey1 = outline_box
            if a.edge == "N":
                at = (div_round(box[0] + box[2], 2), ey0)
            elif a.edge == "S":
                at = (div_round(box[0] + box[2], 2), ey1)
            elif a.edge == "W":
                at = (ex0, div_round(box[1] + box[3], 2))
            else:
                at = (ex1, div_round(box[1] + box[3], 2))
            d = abs(edge_offset(a, box, outline_box))
            if d > tol:
                out.append(_Result("edge", d, tol, "mm", at, d - tol))
    if a.rot is not None:
        delta = (rot - a.rot) % FULL_TURN_MDEG
        theta = min(delta, FULL_TURN_MDEG - delta)
        if theta > rot_tol:
            out.append(
                _Result(
                    "rot", theta, rot_tol, "deg", (x, y), _chord(_radius(cache, i, pose), theta - rot_tol)
                )
            )
    if a.side is not None and side != a.side:
        out.append(_Result("side", 1, 0, "count", (x, y), 2 * _radius(cache, i, pose)))
    return out


@dataclass(frozen=True)
class _State(RuleState):
    cache: ShapeCache
    by_row: Mapping[int, tuple[Anchor, ...]]
    outline_box: tuple[int, int, int, int]
    tol: int
    rot_tol: int
    terms: Mapping[int, tuple[int, int]]


def _side_of(placement: Placement, i: int) -> Side:
    return "bottom" if int(placement.side[i]) else "top"


class HardAnchor:
    id = "HARD-ANCHOR"
    tier: Tier = "HARD"
    version = 1
    default_priority: Priority | None = None
    params: Mapping[str, Param] = {
        "rot_tol_mdeg": Param(
            0,
            "mdeg",
            "provisional default: rotations are discrete, so exact",
            minimum=0,
            keys=frozenset({"part"}),
            stricter="lower",
        ),
        "tolerance_mm": Param(
            0.05,
            "mm",
            "provisional default: about half of a typical 0.1 mm connector tolerance",
            minimum=0.0,
            keys=frozenset({"part"}),
            stricter="lower",
        ),
    }
    needs: frozenset[str] = frozenset()

    def _tolerances(self, ctx: RuleContext) -> tuple[int, int]:
        """Position tolerance (nm) and rotation tolerance (mdeg) in force for this run."""
        tol = mm_to_nm(float(ctx.param("tolerance_mm", self.params)))
        return tol, int(ctx.param("rot_tol_mdeg", self.params))

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        ctx = with_overrides(ctx, static, intent, self.params)
        tol, rot_tol = self._tolerances(ctx)
        by_row: dict[int, list[Anchor]] = {}
        for a in resolve_limits(static, parse_anchors(static, intent), ctx, self.params):
            if a.row is not None:
                by_row.setdefault(a.row, []).append(a)
        o = placement.outline.outer.pts
        outline_box = (int(o[:, 0].min()), int(o[:, 1].min()), int(o[:, 0].max()), int(o[:, 1].max()))
        cache = ShapeCache(static)
        frozen = {r: tuple(v) for r, v in by_row.items()}
        terms: dict[int, tuple[int, int]] = {}
        for r, anchors in frozen.items():
            pose = _pose(placement, r)
            res = [x for a in anchors for x in check_anchor(a, cache, pose, outline_box, tol, rot_tol)]
            terms[r] = (len(res), sum(x.magnitude for x in res))
        return _State(cache, frozen, outline_box, tol, rot_tol, terms)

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
        out: list[Violation] = []
        ctx = with_overrides(ctx, static, intent, self.params)
        for a in resolve_limits(static, parse_anchors(static, intent), ctx, self.params):
            if a.row is None:
                ctx.unknown(
                    "other", f"{self.id}: component {a.token!r} of anchor {a.entry!r} not found", ids=()
                )
                continue
            i = a.row
            fp = static.footprints[i]
            pose = _pose(placement, i)
            if a.edge is not None and not st.cache.place(i, *pose).side(pose[3]):
                ctx.unknown(
                    "courtyard_missing",
                    f"{self.id}: no courtyard, edge check of anchor {a.entry!r} skipped",
                    refs=(fp.ref,),
                    ids=(fp.key,),
                )
            for r in check_anchor(a, st.cache, pose, st.outline_box, st.tol, st.rot_tol):
                disc = f"{a.entry}/{r.check}"
                # a position finding aims at the point it measured to (see ``check_anchor``)
                aim = r.at if r.check == "pos" else a.at
                at_kicad = None if aim is None else (aim[0] + static.origin[0], aim[1] + static.origin[1])
                out.append(
                    Violation(
                        self.id,
                        (fp.key,),
                        (fp.ref,),
                        disc,
                        r.measured,
                        r.limit,
                        r.unit,
                        r.at,
                        magnitude=r.magnitude,
                        side=_side_of(placement, i),
                        limit_ref=(a.rot_ref if r.check == "rot" else a.tol_ref)
                        if r.check != "side"
                        else None,
                        extra={
                            "ref": fp.ref,
                            "check": r.check,
                            "locked": bool(placement.locked[i]),
                            "at": at_kicad,
                            "edge": a.edge,
                            "overhang": a.overhang,
                            "rot_deg": a.rot_deg,
                            "side": a.side_name,
                            "rot_now": pose[2],
                        },
                    )
                )
        return out

    # ------------------------------------------------------------------ search face

    def _new(self, st: _State, move: Move) -> dict[int, tuple[int, int]]:
        out: dict[int, tuple[int, int]] = {}
        for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True):
            anchors = st.by_row.get(r)
            if anchors is None:
                continue
            res = [
                q
                for a in anchors
                for q in check_anchor(a, st.cache, (x, y, rot, sd), st.outline_box, st.tol, st.rot_tol)
            ]
            out[r] = (len(res), sum(q.magnitude for q in res))
        return out

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        count = mag = 0
        for r, (c, m) in self._new(state, move).items():
            oc, om = state.terms[r]
            count += c - oc
            mag += m - om
        return Delta(count, mag, 0.0)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        new = self._new(state, move)
        if not new:
            return state
        terms = dict(state.terms)
        terms.update(new)
        return _State(state.cache, state.by_row, state.outline_box, state.tol, state.rot_tol, terms)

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
        """Instances are the approved anchors whose part resolves; one fires when any of its checks fails."""
        checked = sum(1 for a in parse_anchors(static, intent) if a.row is not None)
        return checked, len({v.discriminator.partition("/")[0] for v in violations})

    def hint(self, v: Violation) -> str:
        f = v.extra
        ref = v.refs[0]
        if not f:
            return f"{ref} does not match its anchor ({v.discriminator})."
        measured = f"{nm_to_mm(v.measured):g}"
        if f["check"] == "pos" and f["at"] is not None and f["edge"] is not None:
            k = 0 if f["edge"] in ("N", "S") else 1
            text = (
                f"{ref} is {measured} mm along the {f['edge']} edge from its anchor position "
                f"({'xy'[k]} {nm_to_mm(f['at'][k]):g} mm)."
            )
        elif f["check"] == "pos" and f["at"] is not None:
            text = (
                f"{ref} is {measured} mm from its anchor position "
                f"({nm_to_mm(f['at'][0]):g}, {nm_to_mm(f['at'][1]):g}) mm."
            )
        elif f["check"] == "edge":
            ov = f["overhang"]
            how = f"overhang {nm_to_mm(ov):g} mm" if ov >= 0 else f"{nm_to_mm(-ov):g} mm inside it"
            text = f"{ref} should sit on the {f['edge']} edge ({how}); off by {measured} mm."
        elif f["check"] == "rot":
            text = f"{ref} rotation {mdeg_to_deg(f['rot_now']):g} deg, anchor wants {f['rot_deg']:g} deg."
        else:
            text = f"{ref} must be on the {f['side']} side."
        return text + (" (locked)" if f["locked"] else "")

    def fix_actions(self, v: Violation) -> list[FixAction]:
        f = v.extra
        if not f or f["locked"]:
            return []
        ref, check = f["ref"], f["check"]
        if check == "pos" and f["at"] is not None:
            return [
                FixAction("move_to", {"ref": ref, "x_mm": nm_to_mm(f["at"][0]), "y_mm": nm_to_mm(f["at"][1])})
            ]
        if check == "edge" and f["edge"] is not None:
            return [FixAction("snap_to_edge", {"ref": ref, "side": f["edge"]})]
        if check == "rot" and f["rot_deg"] is not None:
            return [FixAction("rotate", {"ref": ref, "rot_deg": f["rot_deg"]})]
        if check == "side" and f["side"] is not None:
            return [FixAction("flip", {"ref": ref, "side": f["side"]})]
        return []


def _pose(placement: Placement, i: int) -> Pose:
    return (int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i]))


REGISTRY.register(HardAnchor())
