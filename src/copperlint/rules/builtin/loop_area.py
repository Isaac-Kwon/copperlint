"""LOOP-AREA: area of the switching hot loops named in the intent.

Each approved ``hot_loops`` entry is an ordered pin list that closes back to its first pin. Two
measurements exist:

* placement estimate: consecutive pins are joined by straight segments (a pin token that names several pads
  of one part is the centroid of those pads, bottom-side pads at the bottom copper layer's height);
* routed measurement: a hop inside one part stays straight, a hop between parts on one net follows the
  shortest copper path of that net (including via steps and straight crossings of pours), read from the
  shared copper model.

The area is the magnitude of the loop's vector area, so a loop that doubles back on itself cancels and a
vertical loop (forward path on one layer, return on another) counts with its layer gap. Without hot loops
in the intent there is nothing to measure: the rule reports not applicable. It never guesses a loop from the
netlist.

Cost per loop is the area over the square of a board size constant, ``L0``, the root of the summed courtyard
areas. Only placement-estimate loops move the cost when parts move. A routed loop is measured on copper that
a placement move does not touch: it is held at its start value (``delta_cost`` is zero for it), and the
placer works on boards whose copper it may discard.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel, PadRef, vector_area_magnitude
from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm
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
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._soft_common import courtyard_l0
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "LOOP-AREA"
MM2 = 1_000_000 * 1_000_000

PARAMS: Mapping[str, Param] = {
    "mode": Param(
        "auto",
        "choice",
        "provisional default: routed copper when every same-net hop has a path, else the placement estimate",
        choices=("auto", "placement", "routed"),
        keys=frozenset({"group"}),
    ),
    "max_area_mm2": Param(
        0.0,
        "mm2",
        "provisional default: 0 means no limit, the loop only adds cost; to be set from a corpus percentile "
        "once hot loops are measured",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    **{
        f"max_area_mm2_{kind}": Param(
            0.0,
            "mm2",
            f"provisional default: 0 means loop kind {kind} has no limit of its own and takes "
            "max_area_mm2; a gate, bootstrap, snubber, DC-link or clamp loop is far smaller than the "
            "power loop, so one limit for all kinds is wrong, but no source gives a number (every "
            "value is a required input)",
            minimum=0.0,
            keys=frozenset({"group"}),
            stricter="lower",
        )
        for kind in ("gate", "bootstrap", "snubber", "dclink", "clamp")
    },
    "include_vertical": Param(
        True,
        "flag",
        "provisional default: count the layer gap of a loop that climbs through vias or planes",
    ),
}

Pose = tuple[int, int, int, int]
Pt3 = tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class _Term:
    token: str
    pads: tuple[tuple[int, int], ...]
    """``(footprint row, pad index)``, sorted."""
    z: tuple[tuple[int, int], ...]
    """Per pad: height when the part is on top, when it is on the bottom."""

    @property
    def refs(self) -> tuple[PadRef, ...]:
        return tuple(PadRef(r, p) for r, p in self.pads)


@dataclass(frozen=True, slots=True)
class _Loop:
    id: str
    terms: tuple[_Term, ...]
    mode: str
    """``placement`` or ``routed``."""
    limit: int | None
    """Area limit in nm2, if any."""
    limit_ref: Limit
    """Where the area limit came from."""
    routed_area: int
    """Routed area in nm2 (``routed`` only)."""
    routed_hop_net: str | None
    """Net of the longest copper hop (``routed`` only)."""
    rows: frozenset[int]
    kind: str = "main"
    """Loop kind of the entry (``main`` when absent)."""


@dataclass(frozen=True)
class _Model:
    fps: tuple[Footprint, ...]
    loops: tuple[_Loop, ...]
    l0: int
    vertical: bool
    row_loops: Mapping[int, tuple[int, ...]]
    checked: int


@dataclass(frozen=True)
class _State(RuleState):
    model: _Model
    poses: px.Poses
    costs: tuple[float, ...]
    """Per loop; routed loops are held at their start value."""
    weight: float


# --------------------------------------------------------------------------- model


def pads_of_token(fp: Footprint, token: str) -> tuple[int, ...]:
    """All pads whose number is ``token``; if none, all pads with that pin function."""
    by_number = tuple(i for i, p in enumerate(fp.pads) if p.number == token)
    if by_number:
        return by_number
    return tuple(i for i, p in enumerate(fp.pads) if p.pinfunction == token)


def _pad_heights(copper: CopperModel, fp: Footprint, pad_index: int) -> tuple[int, int]:
    """Height of the pad's copper (its top-most layer) for a part on top and on the bottom."""
    names = fp.pads[pad_index].layers
    out: list[int] = []
    for side in (0, 1):
        layers: set[int] = set()
        for name in names:
            if name == "*.Cu":
                layers.update(range(len(copper.layers)))
            elif name.endswith(".Cu"):
                if side == 1 and name in ("F.Cu", "B.Cu"):
                    name = "B.Cu" if name == "F.Cu" else "F.Cu"
                found = copper.layer_of(name)
                if found is not None:
                    layers.add(found)
        out.append(copper.z[min(layers)] if layers else 0)
    return out[0], out[1]


def _centroid(model_fps: Sequence[Footprint], term: _Term, pose_of: px.PoseGetter, vertical: bool) -> Pt3:
    sx = sy = sz = 0
    for (row, pi), (z_top, z_bottom) in zip(term.pads, term.z, strict=True):
        pose = pose_of(row)
        c = px.pad_centre(model_fps[row], pi, pose)
        sx += c[0]
        sy += c[1]
        sz += z_bottom if pose[3] else z_top
    n = len(term.pads)
    return div_round(sx, n), div_round(sy, n), div_round(sz, n) if vertical else 0


def _points(model: _Model, loop: _Loop, pose_of: px.PoseGetter) -> list[Pt3]:
    return [_centroid(model.fps, t, pose_of, model.vertical) for t in loop.terms]


def _area(points: Sequence[Pt3]) -> int:
    return vector_area_magnitude(points) if len(points) >= 3 else 0


def _copper_for(ctx: RuleContext, static: BoardStatic, placement: Placement, routing: Routing) -> CopperModel:
    shared = ctx.copper
    if isinstance(shared, CopperModel):
        return shared
    return CopperModel(static, placement, routing)


def _build(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> _Model:
    fps = static.footprints
    resolver = px.Resolver(static, intent)
    copper = _copper_for(ctx, static, placement, routing)
    has_copper = bool(routing.tracks or routing.arcs or routing.zones)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    vertical = bool(ctx.param("include_vertical", PARAMS))
    l0 = courtyard_l0(static)
    if l0 <= 0:
        l0 = mm_to_nm(1.0)
        ctx.unknown("courtyard_missing", "no courtyard area on the board; loop areas are normalised by 1 mm")

    loops: list[_Loop] = []
    checked = 0
    entries = sorted(
        enumerate(approved(intent, "hot_loops")),
        key=lambda t: (str(t[1].get("id", "")), t[0]),
    )
    for _, entry in entries:
        eid = str(entry.get("id", ""))
        keys = (group_key(f"hot_loops/{eid}"),)
        mode = str(ctx.limit_for("mode", PARAMS, keys).value)
        kind = str(entry.get("kind") or "main")
        limit_ref = ctx.limit_for("max_area_mm2", PARAMS, keys)
        if kind != "main" and f"max_area_mm2_{kind}" in PARAMS and limit_ref.layer == "default":
            # the entry and the board gave no area limit: the kind's own limit applies (0 = none)
            limit_ref = ctx.limit_for(f"max_area_mm2_{kind}", PARAMS, keys)
        limit_mm2 = float(limit_ref.value)
        limit = round(limit_mm2 * MM2) if limit_mm2 > 0 else None

        terms: list[_Term] = []
        ok = True
        for token in px.as_list(entry.get("pins")):
            ref, pad = px.split_pin(str(token))
            row = resolver.row_of_token(ref)
            idx = pads_of_token(fps[row], pad) if row is not None else ()
            if row is None or not idx:
                ctx.unknown("other", f"hot loop {eid}: pin {token} not found")
                ok = False
                break
            heights = tuple(_pad_heights(copper, fps[row], i) for i in idx)
            terms.append(_Term(str(token), tuple((row, i) for i in idx), heights))
        if not ok or len(terms) < 3:
            continue
        refs = [t.refs for t in terms]
        estimate = copper.loop_polygon(refs, copper=False)
        if any(h.kind == "unconnected" for h in estimate.hops):
            ctx.unknown(
                f"{RULE_ID}:hop_not_connected",
                f"hot loop {eid}: two consecutive pins share neither a part nor a net",
            )
            continue
        rows = frozenset(r for t in terms for r, _ in t.pads)
        checked += 1
        routed = None
        if mode != "placement" and has_copper:
            routed = copper.loop_polygon(refs, copper=True)
            if not routed.complete:
                ctx.unknown(f"{RULE_ID}:unrouted", f"hot loop {eid}: a hop has no copper path")
                routed = None
        if mode == "routed" and routed is None:
            checked -= 1
            continue
        if routed is not None:
            area = routed.area2 if vertical else _area([(x, y, 0) for x, y, _ in routed.points])
            hop_net = max(
                (h for h in routed.hops if h.kind == "copper"),
                key=lambda h: (h.length, h.net or ""),
                default=None,
            )
            loops.append(
                _Loop(
                    eid,
                    tuple(terms),
                    "routed",
                    limit,
                    limit_ref,
                    area,
                    hop_net.net if hop_net is not None else None,
                    rows,
                    kind,
                )
            )
        else:
            loops.append(_Loop(eid, tuple(terms), "placement", limit, limit_ref, 0, None, rows, kind))

    row_loops: dict[int, list[int]] = {}
    for li, loop in enumerate(loops):
        if loop.mode == "placement":
            for r in sorted(loop.rows):
                row_loops.setdefault(r, []).append(li)
    return _Model(fps, tuple(loops), l0, vertical, {r: tuple(v) for r, v in row_loops.items()}, checked)


# --------------------------------------------------------------------------- evaluation


def _loop_area(model: _Model, loop: _Loop, pose_of: px.PoseGetter) -> int:
    if loop.mode == "routed":
        return loop.routed_area
    return _area(_points(model, loop, pose_of))


def _cost(model: _Model, area: int) -> float:
    return area / (model.l0 * model.l0)


def _costs(model: _Model, poses: px.Poses) -> tuple[float, ...]:
    return tuple(_cost(model, _loop_area(model, loop, poses.at)) for loop in model.loops)


def _far_corner(model: _Model, loop: _Loop, pts: Sequence[Pt3]) -> tuple[int, int | None]:
    """Index of the terminal whose removal shrinks the area most, and the index of its anchor terminal."""
    n = len(pts)
    full = _area(pts)
    best, best_gain = 0, None
    for i in range(n):
        gain = full - _area([p for k, p in enumerate(pts) if k != i])
        if best_gain is None or gain > best_gain:
            best, best_gain = i, gain
    far_rows = {r for r, _ in loop.terms[best].pads}
    anchor: int | None = None
    best_d = None
    for k in ((best + 1) % n, (best - 1) % n):
        if {r for r, _ in loop.terms[k].pads} & far_rows:
            continue
        d = (
            (pts[k][0] - pts[best][0]) ** 2
            + (pts[k][1] - pts[best][1]) ** 2
            + (pts[k][2] - pts[best][2]) ** 2
        )
        if best_d is None or d < best_d:
            anchor, best_d = k, d
    return best, anchor


def _violation(model: _Model, loop: _Loop, area: int, poses: px.Poses) -> Violation:
    pose_of = poses.at
    pts = _points(model, loop, pose_of)
    placement_area = _area(pts)
    far, anchor = _far_corner(model, loop, pts)
    fps = model.fps
    rows = sorted({r for r, _ in (p for t in loop.terms for p in t.pads)}, key=lambda r: fps[r].key)
    n = len(pts)
    at = (div_round(sum(p[0] for p in pts), n), div_round(sum(p[1] for p in pts), n))
    sides = {poses.side[r] for r in rows}
    far_ref, far_pin = px.split_pin(loop.terms[far].token)
    extra: dict[str, Any] = {
        "loop": loop.id,
        "kind": loop.kind,
        "mode": loop.mode,
        "area_mm2": area / MM2,
        "placement_mm2": placement_area / MM2,
        "far_ref": far_ref,
        "far_pin": far_pin,
    }
    if anchor is not None:
        a_ref, a_pin = px.split_pin(loop.terms[anchor].token)
        extra["anchor_ref"], extra["anchor_pin"] = a_ref, a_pin
    if loop.routed_hop_net is not None:
        extra["reroute_net"] = loop.routed_hop_net
    return Violation(
        RULE_ID,
        tuple(fps[r].key for r in rows),
        tuple(fps[r].ref for r in rows),
        f"{loop.id}|{loop.mode}",
        area,
        loop.limit,
        "mm2",
        at,
        cost=_cost(model, area),
        side="both" if len(sides) > 1 else ("bottom" if sides == {1} else "top"),
        pins=tuple(t.token for t in loop.terms),
        extra=extra,
        limit_ref=loop.limit_ref if loop.limit is not None else None,
    )


# --------------------------------------------------------------------------- rule


class LoopArea:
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
        if not approved(intent, "hot_loops"):
            ctx.not_applicable("the intent names no hot loops")
            return []
        model = _build(static, placement, routing, intent, ctx)
        poses = px.Poses.of(placement)
        out: list[Violation] = []
        for loop in model.loops:
            area = _loop_area(model, loop, poses.at)
            if area > 0:
                out.append(_violation(model, loop, area, poses))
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
        """Instances are the hot loops that could be measured."""
        model = _build(static, placement, routing, intent, ctx)
        return len(model.loops), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        model = _build(static, placement, routing, intent, ctx)
        poses = px.Poses.of(placement)
        return _State(model, poses, _costs(model, poses), ctx.weight)

    def _after(self, state: _State, move: Move) -> tuple[px.Poses, dict[int, float]]:
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        poses = state.poses.moved(new)
        hit: set[int] = set()
        for r in move.rows:
            hit.update(state.model.row_loops.get(r, ()))
        return poses, {
            i: _cost(state.model, _loop_area(state.model, state.model.loops[i], poses.at))
            for i in sorted(hit)
        }

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the weighted cost of the placement-estimate loops the moved parts belong to. Routed
        loops are held at their start value: copper does not move with a part."""
        assert isinstance(state, _State)
        _, after = self._after(state, move)
        diff = math.fsum(c - state.costs[i] for i, c in after.items())
        return Delta(0, 0, state.weight * diff)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        poses, after = self._after(state, move)
        costs = tuple(after.get(i, c) for i, c in enumerate(state.costs))
        return _State(state.model, poses, costs, state.weight)

    def hint(self, v: Violation) -> str:
        e = v.extra
        mode = "routed" if e.get("mode") == "routed" else "placement estimate"
        kind = e.get("kind")
        label = f"{kind} loop" if kind and kind != "main" else "Hot loop"
        text = f"{label} {e.get('loop')} encloses {e.get('area_mm2', 0.0):.1f} mm2 ({mode}"
        if e.get("mode") == "routed":
            text += f"; placement estimate {e.get('placement_mm2', 0.0):.1f} mm2; path = shortest copper"
        text += ")"
        if v.limit is not None:
            text += f", limit {v.limit / MM2:.1f} mm2"
        text += f"; {e.get('far_ref')} pin {e.get('far_pin')} is the far corner."
        return text

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        out: list[FixAction] = []
        if "anchor_ref" in e:
            out.append(px.place_adjacent(str(e["far_ref"]), str(e["anchor_ref"]), str(e["anchor_pin"])))
        lead = str(e.get("anchor_ref") or (v.refs[0] if v.refs else ""))
        members = [r for r in v.refs if r != lead][:40]
        args: dict[str, Any] = {"who": lead, "members": members}
        out.append(FixAction("pack_and_lock_group", args))
        if "reroute_net" in e:
            out.append(FixAction("reroute_hint", {"net": str(e["reroute_net"])}))
        return out


REGISTRY.register(LoopArea())
