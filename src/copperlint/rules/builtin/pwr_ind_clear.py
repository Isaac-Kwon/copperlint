# ruff: noqa: E501
"""PWR-IND-CLEAR: copper under a power inductor and sensitive parts in the stray field of an unshielded one.

For every approved ``regulators`` entry that names an ``inductor`` the rule judges three things, each only
where the inductor's shielding allows it. The shielding is the entry's ``inductor_shielding`` (``shielded``,
``semi_shielded`` or ``unshielded``); when the entry says nothing it is read from one unambiguous word in the
footprint name or the part's value / description ("Unshielded", "SemiShielded", "Shielded"), and the word is
named in the finding. It is never guessed from anything else: an inductor whose shielding stays unknown is
listed as unjudged (count and references) and only ``trace_under`` is checked on it.

* ``trace_under`` (any shielding): copper of a signal net (tracks, arcs, vias; not ground, power or plane
  nets, not the regulator's own switch, input, output or ignored nets) inside the inductor body on its own
  layer and on the next copper layer. The body is the mount-side courtyard box, else the box around the pads.
  Cost: overlapped area over body area.
* ``pour_under``: filled pour pieces of any net, ground included, inside the body on the inductor's own outer
  layer, as set by ``no_pour_under`` (``unshielded``: only unshielded inductors, the default; ``all``;
  ``none``). Inner layers are never judged: many converter data sheets ask for a solid ground plane under a
  shielded inductor. Cost: overlapped area over body area.
* ``near_sensitive`` (unshielded and semi-shielded): a sensitive part whose courtyard lies within the stray
  radius of the body. Sensitive parts are data converters, references, crystals and oscillators (facts role),
  and parts with a pad on a net PWR-SW-CLEAR calls sensitive (analog nets of the mixed-signal sections, sensitive
  net classes, the entry's ``sensitive_nets``, its feedback net, high-impedance guarded nets). The regulator's
  own parts are never judged. Sides are ignored: the field passes through the board. Cost: the shortfall over
  the radius, ``(radius - gap) / radius``, like THERM-SEP; moving a part only recomputes the pairs it is in.

Copper findings do not move with a placement move, so ``delta_cost`` holds them at their start value.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from copperlint.copper import Capsule, CopperModel
from copperlint.copper.kernels import isqrt_round
from copperlint.core.geometry import gap, overlap_area
from copperlint.core.model import BoardStatic, Footprint, Placement, Polygon, Routing
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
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
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin._extent import cover
from copperlint.rules.builtin._mixed import quiet, read_converters, read_references, roles_of
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.builtin._return_common import net_kinds, plane_nets
from copperlint.rules.builtin._soft_common import Pose, polygon_box, poses
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PWR-IND-CLEAR"
_KEYS: frozenset[KeyKind] = frozenset({"group"})
MM2 = 1_000_000 * 1_000_000

PARAMS: Mapping[str, Param] = {
    "stray_radius_mm": Param(
        3.0,
        "mm",
        "(heuristic) smallest distance from the body of an unshielded or semi-shielded inductor to the courtyard "
        "of a sensitive part; vendor layout notes ask to keep sensitive circuits away from an open-core coil "
        "without giving a distance (secondary), so the value is a few millimetres, about one 3 mm coil body. "
        "The radius is the larger of this and stray_body_k times the body's larger dimension",
        minimum=0.0,
        keys=_KEYS,
        stricter="higher",
    ),
    "stray_body_k": Param(
        1.0,
        "ratio",
        "(heuristic) the stray field of a coil reaches about one body size from it, so a large coil keeps "
        "sensitive parts farther away; no document gives the factor",
        minimum=0.0,
        keys=_KEYS,
        stricter="higher",
    ),
    "no_pour_under": Param(
        "unshielded",
        "none",
        "(heuristic) which inductors may not have a pour under the body on their own layer: `unshielded` "
        "(default), `all` or `none`. Only the inductor's own outer layer is judged: converter data sheets "
        "often want a solid ground plane under shielded coils, so the default leaves them alone",
        choices=("unshielded", "all", "none"),
        keys=_KEYS,
    ),
}

_WORD = re.compile(r"(?<![a-z])(un[-_ ]?shielded|semi[-_ ]?shielded|shielded)(?![a-z])")
_PLACEMENT_ROLES = frozenset({"crystal", "oscillator"})


def shielding_from_text(text: str) -> str | None:
    """The one shielding class a footprint name or description names, else None (none or contradicting)."""
    found: set[str] = set()
    for m in _WORD.finditer(text.lower()):
        w = m.group(1)
        found.add(
            "unshielded" if w.startswith("un") else "semi_shielded" if w.startswith("semi") else "shielded"
        )
    return next(iter(found)) if len(found) == 1 else None


def read_shielding(fp: Footprint, declared: str | None) -> tuple[str | None, str]:
    """``(class, evidence)``: the entry's statement first, else one unambiguous word in the footprint."""
    if declared is not None:
        return declared, "intent inductor_shielding"
    sources = [("footprint name", fp.lib_id)]
    sources += [(f"{k} field", v) for k, v in fp.fields if k.lower() in ("value", "description")]
    got = [(shielding_from_text(t), f"{what} {t!r}") for what, t in sources]
    classes = {c for c, _ in got if c is not None}
    if len(classes) == 1:
        return next((c, e) for c, e in got if c is not None)
    return None, ""


@dataclass(frozen=True, slots=True)
class _Ind:
    reg: sw.Regulator
    row: int
    shielding: str | None
    evidence: str
    sensitive: tuple[int, ...]
    radius_mm: Limit
    k: Limit
    pour: Limit


@dataclass(frozen=True, slots=True)
class _Pair:
    ind: int
    """Index into the inductors."""
    sens: int
    """Footprint row of the sensitive part."""
    base: int
    k_ppm: int


@dataclass(frozen=True, slots=True)
class _Val:
    gap: int
    radius: int
    cost: float


@dataclass(frozen=True)
class _State(RuleState):
    fps: tuple[Footprint, ...]
    inds: tuple[_Ind, ...]
    pairs: tuple[_Pair, ...]
    by_row: Mapping[int, tuple[int, ...]]
    pose: tuple[Pose, ...]
    values: tuple[_Val, ...]
    weight: float


def _skip(fp: Footprint) -> bool:
    return bool({"dnp", "board_only"} & set(fp.attributes))


def _sensitive_rows(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, reg: sw.Regulator
) -> tuple[int, ...]:
    q = quiet(ctx)
    rows: set[int] = {c.row for c in read_converters(static, intent, q, RULE_ID)}
    rows |= {r.row for r in read_references(static, intent, q, RULE_ID)}
    roles = roles_of(ctx.facts)
    nets = sw.sensitive_nets(static, intent, q, reg)
    for i, fp in enumerate(static.footprints):
        if roles.get(fp.key) in _PLACEMENT_ROLES or any(p.net in nets for p in fp.pads):
            rows.add(i)
    own = {reg.ic, *(() if reg.inductor is None else (reg.inductor,)), *reg.input_caps, *reg.output_caps}
    for i, fp in enumerate(static.footprints):
        if any(p.net in reg.switch_nets for p in fp.pads):
            own.add(i)
    return tuple(sorted(r for r in rows - own if not _skip(static.footprints[r])))


def _inductors(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, record: bool) -> list[_Ind]:
    base = ctx if record else quiet(ctx)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    out: list[_Ind] = []
    for reg in sw.read_regulators(static, intent, base, RULE_ID):
        if reg.inductor is None or _skip(static.footprints[reg.inductor]):
            continue
        keys: list[InstanceKey] = [group_key(f"{sw.SECTION}/{reg.id}")]
        shielding, why = read_shielding(static.footprints[reg.inductor], reg.inductor_shielding)
        out.append(
            _Ind(
                reg,
                reg.inductor,
                shielding,
                why,
                _sensitive_rows(static, intent, ctx, reg)
                if shielding in ("unshielded", "semi_shielded")
                else (),
                ctx.limit_for("stray_radius_mm", PARAMS, keys),
                ctx.limit_for("stray_body_k", PARAMS, keys),
                ctx.limit_for("no_pour_under", PARAMS, keys),
            )
        )
    return out


# --------------------------------------------------------------------------- near_sensitive (placement)


def _body(fp: Footprint, pose: Pose) -> Polygon | None:
    """The inductor body at ``pose``: the box around its mount-side courtyard (else its pad boxes)."""
    polys = cover(fp, pose)
    if not polys:
        return None
    x0, y0, x1, y1 = polygon_box(polys)
    return Polygon(np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], dtype=np.int64))


def _value(fps: Sequence[Footprint], pair: _Pair, ind: _Ind, pose: Callable[[int], Pose]) -> _Val:
    body = _body(fps[ind.row], pose(ind.row))
    if body is None:
        return _Val(-1, 0, 0.0)
    x0, y0 = int(body.pts[:, 0].min()), int(body.pts[:, 1].min())
    larger = max(int(body.pts[:, 0].max()) - x0, int(body.pts[:, 1].max()) - y0)
    radius = max(pair.base, div_round(pair.k_ppm * larger, 1_000_000))
    best: int | None = None
    for ps in cover(fps[pair.sens], pose(pair.sens)):
        d = gap(body, ps)
        best = d if best is None else min(best, d)
        if best == 0:
            break
    if best is None:
        return _Val(-1, radius, 0.0)
    if radius > 0 and best < radius:
        return _Val(best, radius, (radius - best) / radius)
    return _Val(best, radius, 0.0)


def _overlay(base: Sequence[Pose], move: Move) -> Callable[[int], Pose]:
    new = {r: (move.x[k], move.y[k], move.rot[k], move.side[k]) for k, r in enumerate(move.rows)}

    def get(row: int) -> Pose:
        return new.get(row) or base[row]

    return get


# --------------------------------------------------------------------------- copper (routed)

# cosine / sine of 22.5 degree steps times 1e9, rounded once at import so every platform gets the same integers
_CAP = tuple(
    (round(math.cos(math.radians(22.5 * k)) * 1e9), round(math.sin(math.radians(22.5 * k)) * 1e9))
    for k in range(1, 8)
)
_BILLION = 1_000_000_000


def _capsule_polygon(c: Capsule) -> Polygon:
    """A track or via as a polygon: the rectangle of the segment and a 7-point round end at each side."""
    r = max(c.width // 2, 1)
    dx, dy = c.b[0] - c.a[0], c.b[1] - c.a[1]
    length = isqrt_round(dx * dx + dy * dy)
    ux, uy = (
        (1_000_000, 0)
        if length == 0
        else (div_round(dx * 1_000_000, length), div_round(dy * 1_000_000, length))
    )
    pts: list[tuple[int, int]] = []

    def at(o: tuple[int, int], c_n: int, c_u: int) -> tuple[int, int]:
        # offset = r * (c_n * normal + c_u * direction) / 1e9; the unit vectors carry a 1e6 scale
        ox = (c_n * -uy + c_u * ux) * r
        oy = (c_n * ux + c_u * uy) * r
        den = _BILLION * 1_000_000
        return o[0] + div_round(ox, den), o[1] + div_round(oy, den)

    pts.append(at(c.a, _BILLION, 0))
    pts.append(at(c.b, _BILLION, 0))
    pts += [at(c.b, cn, su) for cn, su in _CAP]
    pts.append(at(c.b, -_BILLION, 0))
    pts.append(at(c.a, -_BILLION, 0))
    pts += [at(c.a, -cn, -su) for cn, su in _CAP]
    return Polygon(np.array(pts, dtype=np.int64))


def _area(a: Polygon, b: Polygon) -> int:
    return int(overlap_area(a, b))


def _own_nets(reg: sw.Regulator) -> frozenset[str]:
    return frozenset({*reg.switch_nets, *reg.ignore, *(n for n in (reg.input_net, reg.output_net) if n)})


def _has_copper(routing: Routing) -> bool:
    return bool(routing.tracks or routing.arcs or routing.vias or routing.zones)


def _copper(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    inds: Sequence[_Ind],
    ctx: RuleContext,
) -> tuple[list[Violation], int]:
    """``trace_under`` and ``pour_under`` findings and the number of (inductor, kind, layer) checks."""
    if not inds or not _has_copper(routing):
        return [], 0
    model: CopperModel = pp.copper_of(ctx, static, placement, routing)
    kinds = net_kinds(ctx)
    planes = plane_nets(ctx, static)
    found: list[Violation] = []
    checked = 0
    for ind in inds:
        fp = static.footprints[ind.row]
        ring, side = sw.inductor_body(model, static, placement, ind.row)
        if ring is None:
            ctx.unknown(
                f"{RULE_ID}:courtyard_missing", f"inductor {fp.ref} has neither courtyard nor pads", (fp.ref,)
            )
            continue
        body = Polygon(np.array(ring.pts, dtype=np.int64))
        box = ring.bbox
        body_area = _area(body, body) or 1
        l0 = sw.mount_layer(model, side)
        skip = _own_nets(ind.reg)
        lname = model.layers[l0]
        at = ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
        common = {"entry": ind.reg.id, "inductor": fp.ref, "shielding": ind.shielding or "unknown"}
        if ind.evidence:
            common["shielding_evidence"] = ind.evidence
        # trace_under: tracks, arcs and vias of signal nets on the body layer and the next one
        for layer in (l0, *model.adjacent_layers(l0)):
            checked += 1
            for net in model.net_names:
                if net in skip or net in planes or kinds.get(net) in ("ground", "power"):
                    continue
                caps = [s for s in model.copper_shapes(net, layer, box) if isinstance(s, Capsule)]
                total = sum(_area(_capsule_polygon(c), body) for c in caps)
                if total <= 0:
                    continue
                found.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        f"{ind.reg.id}|trace_under|{net}|{model.layers[layer]}",
                        total,
                        0,
                        "mm2",
                        at,
                        cost=min(1.0, total / body_area),
                        nets=(net,),
                        side="bottom" if side else "top",
                        extra={**common, "kind": "trace_under", "net": net, "layer": model.layers[layer]},
                    )
                )
        # pour_under: pour pieces of any net on the inductor's own layer
        mode = str(ind.pour.value)
        if mode == "all" or (mode == "unshielded" and ind.shielding == "unshielded"):
            checked += 1
            if model.ref_unknown(l0, {*model.net_names, *(z.net for z in routing.zones if z.net)}):
                ctx.unknown(
                    f"{RULE_ID}:fill_unknown",
                    f"a zone on {lname} has no fill or is hatched, so the pour under {fp.ref} cannot be judged",
                    (fp.ref,),
                )
            per_net: dict[str, int] = {}
            for isl in model.islands_on(l0):
                if isl.ring.box_hits(*box):
                    got = _area(isl.polygon, body)
                    if got > 0:
                        per_net[isl.net or ""] = per_net.get(isl.net or "", 0) + got
            for net, total in sorted(per_net.items()):
                found.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        f"{ind.reg.id}|pour_under|{net}|{lname}",
                        total,
                        0,
                        "mm2",
                        at,
                        cost=min(1.0, total / body_area),
                        nets=(net,) if net else (),
                        side="bottom" if side else "top",
                        extra={**common, "kind": "pour_under", "net": net, "layer": lname},
                    )
                )
    return found, checked


# --------------------------------------------------------------------------- the rule


class PwrIndClear:
    id = RULE_ID
    holds_routing = True  # copper findings follow the copper, which a placement move leaves in place
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def _state(
        self,
        static: BoardStatic,
        placement: Placement,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        record: bool,
    ) -> _State:
        inds = _inductors(static, intent, ctx, record)
        pairs: list[_Pair] = []
        for i, ind in enumerate(inds):
            if ind.shielding not in ("unshielded", "semi_shielded"):
                continue
            base = mm_to_nm(float(ind.radius_mm.value))
            k_ppm = round(float(ind.k.value) * 1_000_000)
            pairs.extend(_Pair(i, s, base, k_ppm) for s in ind.sensitive)
        by_row: dict[int, list[int]] = {}
        for n, p in enumerate(pairs):
            for r in (inds[p.ind].row, p.sens):
                by_row.setdefault(r, []).append(n)
        pose = poses(placement)
        values = tuple(_value(static.footprints, p, inds[p.ind], pose.__getitem__) for p in pairs)
        return _State(
            static.footprints,
            tuple(inds),
            tuple(pairs),
            {r: tuple(v) for r, v in by_row.items()},
            pose,
            values,
            ctx.weight,
        )

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        s = self._state(static, placement, intent, ctx, True)
        if not s.inds:
            ctx.not_applicable("no approved regulators entry names an inductor")
            return []
        out: list[Violation] = []
        unjudged = sorted({static.footprints[i.row].ref for i in s.inds if i.shielding is None})
        if unjudged:
            ctx.unknown(
                f"{RULE_ID}:shielding_unknown",
                f"{len(unjudged)} inductor(s) with unknown shielding, set inductor_shielding on the regulators "
                f"entry; only trace_under is judged on them: {', '.join(unjudged)}",
                tuple(unjudged),
            )
        for p, v in zip(s.pairs, s.values, strict=True):
            ind = s.inds[p.ind]
            if v.gap < 0:
                ctx.unknown(
                    f"{RULE_ID}:courtyard_missing",
                    f"{ind.reg.id}: a part has neither courtyard nor pads",
                    (static.footprints[ind.row].ref, static.footprints[p.sens].ref),
                )
                continue
            if v.cost <= 0.0:
                continue
            a, b = static.footprints[ind.row], static.footprints[p.sens]
            pa, pb = s.pose[ind.row], s.pose[p.sens]
            sides = {pa[3], pb[3]}
            out.append(
                Violation(
                    RULE_ID,
                    (a.key, b.key),
                    (a.ref, b.ref),
                    f"{ind.reg.id}|near_sensitive",
                    v.gap,
                    v.radius,
                    "mm",
                    (pb[0], pb[1]),
                    cost=v.cost,
                    limit_ref=ind.radius_mm,
                    side="both" if len(sides) == 2 else ("bottom" if pa[3] else "top"),
                    extra={
                        "kind": "near_sensitive",
                        "entry": ind.reg.id,
                        "inductor": a.ref,
                        "sensitive": b.ref,
                        "shielding": ind.shielding or "unknown",
                        "shielding_evidence": ind.evidence,
                        "dx": pb[0] - pa[0],
                        "dy": pb[1] - pa[1],
                        "inductor_locked": bool(placement.locked[ind.row]),
                        "sensitive_locked": bool(placement.locked[p.sens]),
                    },
                )
            )
        copper, _ = _copper(static, placement, routing, s.inds, ctx)
        return [*out, *copper]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the (inductor, sensitive part) pairs plus the (inductor, copper check) pairs."""
        s = self._state(static, placement, intent, quiet(ctx), False)
        _, checked = _copper(static, placement, routing, s.inds, quiet(ctx))
        return len(s.pairs) + checked, len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return self._state(static, placement, intent, ctx, False)

    def _after(self, state: _State, move: Move) -> dict[int, _Val]:
        pose = _overlay(state.pose, move)
        touched: set[int] = set()
        for r in move.rows:
            touched.update(state.by_row.get(r, ()))
        return {
            n: _value(state.fps, state.pairs[n], state.inds[state.pairs[n].ind], pose)
            for n in sorted(touched)
        }

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        after = self._after(state, move)
        old = math.fsum(state.values[n].cost for n in after)
        new = math.fsum(v.cost for v in after.values())
        return Delta(0, 0, state.weight * (new - old))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        after = self._after(state, move)
        pose = list(state.pose)
        for k, r in enumerate(move.rows):
            pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
        values = tuple(after.get(n, v) for n, v in enumerate(state.values))
        return _State(state.fps, state.inds, state.pairs, state.by_row, tuple(pose), values, state.weight)

    def hint(self, v: Violation) -> str:
        e = v.extra
        how = f" ({e['shielding_evidence']})" if e.get("shielding_evidence") else ""
        if e.get("kind") == "near_sensitive":
            return (
                f"{e.get('sensitive')} is {fmt_mm(v.measured)} mm from the {str(e.get('shielding')).replace('_', '-')} "
                f"inductor {e.get('inductor')}{how}; keep at least {fmt_mm(v.limit or 0)} mm between them."
            )
        what = "signal copper of" if e.get("kind") == "trace_under" else "pour copper of"
        return (
            f"{what} {e.get('net') or 'an unnamed net'} lies under the inductor {e.get('inductor')} on "
            f"{e.get('layer')} (overlap {v.measured / MM2:.3f} mm2){how}; "
            + (
                "reroute it clear of the coil."
                if e.get("kind") == "trace_under"
                else "cut the pour out under the coil."
            )
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        if e.get("kind") == "trace_under":
            return [FixAction("reroute_hint", {"net": str(e.get("net", "")), "change": "layer"})]
        if e.get("kind") == "pour_under":
            return [FixAction("reroute_hint", {"net": str(e.get("net", "")), "change": "cut_out_pour"})]
        short = (v.limit or 0) - v.measured
        dx, dy = int(e.get("dx", 0)), int(e.get("dy", 0))
        norm = math.isqrt(dx * dx + dy * dy)
        ux, uy = (dx, dy) if norm else (1, 0)
        norm = norm or 1
        sx, sy = div_round(short * ux, norm), div_round(short * uy, norm)
        if not e.get("sensitive_locked"):
            return [
                FixAction("nudge", {"ref": str(e["sensitive"]), "dx_mm": nm_to_mm(sx), "dy_mm": nm_to_mm(sy)})
            ]
        if not e.get("inductor_locked"):
            return [
                FixAction(
                    "nudge", {"ref": str(e["inductor"]), "dx_mm": nm_to_mm(-sx), "dy_mm": nm_to_mm(-sy)}
                )
            ]
        return []


REGISTRY.register(PwrIndClear())
