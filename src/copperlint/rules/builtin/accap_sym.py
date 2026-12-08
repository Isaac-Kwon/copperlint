"""ACCAP-SYM: the AC-coupling capacitors of a serial pair are twins.

For a fast differential pair whose two nets each carry one series capacitor (see ``_accap``) the rule
compares the two capacitors:

* ``missing``: only one net of the pair has a series capacitor;
* ``value`` / ``package``: the two capacitors differ in capacitance or body size;
* ``side``: they are on different board sides;
* ``distance``: their distances to the nearest end part (IC or connector pad on the capacitor's nets)
  differ by more than ``max_asym_mm``;
* ``orientation``: their rotations differ by more than ``orient_tol_deg`` modulo 180 degrees (off with
  ``check_orientation`` = 0).

A net with several series capacitors is listed as unknown and not judged. Side, distance and orientation are
exact under placement moves; the other checks do not depend on the placement.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.core.geometry import through_board
from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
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
from copperlint.rules.builtin import _accap as ac
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._prox import as_map, fmt_mm
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "ACCAP-SYM"
_KEYS: frozenset[KeyKind] = frozenset({"net"})

PARAMS: Mapping[str, Param] = {
    "max_asym_mm": Param(
        2.0,
        "mm",
        "(heuristic) allowed difference of the two capacitors' distances to their end part; the sources ask "
        "for symmetric placement and give no number",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "orient_tol_deg": Param(
        5.0,
        "deg",
        "(heuristic) rotation difference, modulo 180 degrees, that still counts as the same orientation",
        minimum=0.0,
    ),
    "check_orientation": Param(1, "flag", "on: compare the rotations of the two capacitors", minimum=0.0),
}

Cell = tuple[int, int]


@dataclass(frozen=True, slots=True)
class _Inst:
    key: str
    p: str
    n: str
    leg_p: ac.Leg
    leg_n: ac.Leg
    rows: frozenset[int]
    asym: Limit
    static_problems: tuple[str, ...]
    """``value`` / ``package`` mismatches, fixed by the netlist."""


@dataclass(frozen=True, slots=True)
class _Model:
    fps: tuple[Footprint, ...]
    thickness: int
    insts: tuple[_Inst, ...]
    missing: tuple[ac.Link, ...]
    orient_tol: int
    check_orient: bool
    by_row: Mapping[int, tuple[int, ...]]


@dataclass(frozen=True)
class _State(RuleState):
    model: _Model
    poses: px.Poses
    costs: tuple[float, ...]
    weight: float


def _build(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, *, note: RuleContext | None = None
) -> _Model:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    sink = note or ctx
    fps = static.footprints
    insts: list[_Inst] = []
    missing: list[ac.Link] = []
    for link in ac.find_links(static, intent, ctx):
        if bool(link.legs_p) != bool(link.legs_n):
            missing.append(link)
            continue
        if len(link.legs_p) != 1 or len(link.legs_n) != 1:
            sink.unknown(
                f"{RULE_ID}:multiple_caps", f"{link.key}: a net has several series capacitors; not judged"
            )
            continue
        lp, ln = link.legs_p[0], link.legs_n[0]
        problems: list[str] = []
        if lp.value_pf is not None and ln.value_pf is not None and lp.value_pf != ln.value_pf:
            problems.append("value")
        if lp.package != ln.package and "unknown" not in (lp.package, ln.package):
            problems.append("package")
        keys: list[InstanceKey] = [net_key(link.p), net_key(link.n)]
        rows = frozenset({lp.cap, ln.cap, *(c[0] for c in lp.ends), *(c[0] for c in ln.ends)})
        insts.append(
            _Inst(
                link.key,
                link.p,
                link.n,
                lp,
                ln,
                rows,
                ctx.limit_for("max_asym_mm", PARAMS, keys),
                tuple(problems),
            )
        )
    by_row: dict[int, list[int]] = {}
    for i, inst in enumerate(insts):
        for r in sorted(inst.rows):
            by_row.setdefault(r, []).append(i)
    return _Model(
        fps,
        static.stackup.board_thickness,
        tuple(insts),
        tuple(missing),
        round(float(ctx.param("orient_tol_deg", PARAMS)) * 1000),
        bool(ctx.param("check_orientation", PARAMS)),
        {r: tuple(v) for r, v in by_row.items()},
    )


def _leg_dist(m: _Model, leg: ac.Leg, pose_of: px.PoseGetter) -> int | None:
    if not leg.ends:
        return None
    best: int | None = None
    cp = pose_of(leg.cap)
    for pad in (leg.near_pad, leg.far_pad):
        a = px.pad_centre(m.fps[leg.cap], pad, cp)
        for er, ep in leg.ends:
            ep_pose = pose_of(er)
            d = through_board(a, cp[3], px.pad_centre(m.fps[er], ep, ep_pose), ep_pose[3], m.thickness)
            if best is None or d < best:
                best = d
    return best


def _rot_diff(a: int, b: int) -> int:
    d = (a - b) % 180_000
    return min(d, 180_000 - d)


def _eval(m: _Model, inst: _Inst, pose_of: px.PoseGetter) -> dict[str, tuple[int, int, float]]:
    """Dynamic checks that fire: name to ``(measured, limit, cost)``."""
    out: dict[str, tuple[int, int, float]] = {}
    pp_, pn_ = pose_of(inst.leg_p.cap), pose_of(inst.leg_n.cap)
    if pp_[3] != pn_[3]:
        out["side"] = (1, 0, 1.0)
    dp, dn = _leg_dist(m, inst.leg_p, pose_of), _leg_dist(m, inst.leg_n, pose_of)
    if dp is not None and dn is not None:
        asym = abs(dp - dn)
        lim = mm_to_nm(float(inst.asym.value))
        if asym > lim:
            out["distance"] = (asym, lim, (asym - lim) / max(lim, 1))
    if m.check_orient:
        rd = _rot_diff(pp_[2], pn_[2])
        if rd > m.orient_tol:
            out["orientation"] = (rd, m.orient_tol, 1.0)
    return out


def _cost(m: _Model, inst: _Inst, pose_of: px.PoseGetter) -> float:
    return math.fsum(c for _, _, c in _eval(m, inst, pose_of).values())


class AccapSym:
    id = RULE_ID
    holds_routing = False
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
        m = _build(static, intent, ctx, note=ctx)
        if not m.insts and not m.missing:
            ctx.not_applicable("no differential pair with series capacitors on a fast net")
            return []
        poses = px.Poses.of(placement)
        fps = m.fps
        out: list[Violation] = []
        for link in m.missing:
            leg = (link.legs_p or link.legs_n)[0]
            fp = fps[leg.cap]
            mate = link.n if link.legs_p else link.p
            out.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    f"{link.key}|missing",
                    1,
                    None,
                    "count",
                    px.pad_centre(fp, leg.near_pad, poses.at(leg.cap)),
                    cost=1.0,
                    nets=(link.p, link.n),
                    extra={"problem": "missing", "cap": fp.ref, "mate": mate, "pair": link.key},
                )
            )
        for inst in m.insts:
            fp_p, fp_n = fps[inst.leg_p.cap], fps[inst.leg_n.cap]
            at = px.pad_centre(fp_p, inst.leg_p.near_pad, poses.at(inst.leg_p.cap))
            base: dict[str, Any] = {
                "pair": inst.key,
                "cap_p": fp_p.ref,
                "cap_n": fp_n.ref,
                "rot_deg_p": poses.rot[inst.leg_p.cap] / 1000,
                "side_p": "bottom" if poses.side[inst.leg_p.cap] else "top",
            }
            for problem in inst.static_problems:
                out.append(
                    Violation(
                        RULE_ID,
                        (fp_p.key, fp_n.key),
                        (fp_p.ref, fp_n.ref),
                        f"{inst.key}|{problem}",
                        1,
                        None,
                        "count",
                        at,
                        cost=1.0,
                        nets=(inst.p, inst.n),
                        extra={**base, "problem": problem},
                    )
                )
            for problem, (measured, limit, cost) in sorted(_eval(m, inst, poses.at).items()):
                unit = "mm" if problem == "distance" else ("count" if problem == "side" else "deg")
                out.append(
                    Violation(
                        RULE_ID,
                        (fp_p.key, fp_n.key),
                        (fp_p.ref, fp_n.ref),
                        f"{inst.key}|{problem}",
                        measured,
                        limit if problem != "side" else None,
                        unit,  # type: ignore[arg-type]
                        at,
                        cost=cost,
                        nets=(inst.p, inst.n),
                        extra={**base, "problem": problem},
                        limit_ref=inst.asym if problem == "distance" else None,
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
        m = _build(static, intent, ctx, note=RuleContext(RULE_ID, 1.0, {}))
        return len(m.insts) + len(m.missing), len({v.discriminator.rsplit("|", 1)[0] for v in violations})

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        m = _build(static, intent, ctx, note=RuleContext(RULE_ID, 1.0, {}))
        poses = px.Poses.of(placement)
        return _State(m, poses, tuple(_cost(m, i, poses.at) for i in m.insts), ctx.weight)

    def _after(self, state: _State, move: Move) -> tuple[px.Poses, dict[int, float]]:
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        poses = state.poses.moved(new)
        hit: set[int] = set()
        for r in move.rows:
            hit.update(state.model.by_row.get(r, ()))
        return poses, {i: _cost(state.model, state.model.insts[i], poses.at) for i in sorted(hit)}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        _, after = self._after(state, move)
        return Delta(0, 0, state.weight * math.fsum(c - state.costs[i] for i, c in after.items()))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        poses, after = self._after(state, move)
        return _State(
            state.model, poses, tuple(after.get(i, c) for i, c in enumerate(state.costs)), state.weight
        )

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        p = e.get("problem")
        pair = e.get("pair")
        if p == "missing":
            return f"{e.get('cap')} AC-couples one net of {pair}; {e.get('mate')} has no series capacitor."
        if p == "distance":
            return (
                f"the AC capacitors {e.get('cap_p')} and {e.get('cap_n')} of {pair} sit at "
                f"distances differing "
                f"by {fmt_mm(v.measured)} mm (limit {fmt_mm(v.limit or 0)} mm): mirror their positions."
            )
        what = {
            "value": "different capacitances",
            "package": "different body sizes",
            "side": "different board sides",
            "orientation": "different orientations",
        }[str(p)]
        return f"the AC capacitors {e.get('cap_p')} and {e.get('cap_n')} of {pair} have {what}."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        if e.get("problem") == "side":
            return [FixAction("flip", {"ref": str(e.get("cap_n")), "side": str(e.get("side_p", "top"))})]
        if e.get("problem") == "orientation":
            return [
                FixAction("rotate", {"ref": str(e.get("cap_n")), "rot_deg": float(e.get("rot_deg_p", 0.0))})
            ]
        return []


REGISTRY.register(AccapSym())
