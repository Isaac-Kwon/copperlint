"""VIA-IN-PAD: a via hole inside an SMD pad, against the fab's via-in-pad policy.

For every via and every SMD pad on a copper layer the via spans, the drill disc (centre ``at``, radius
``drill / 2``) is tested against the pad outline; positive overlap area means the via is in the pad
(tangent contact is not). Magnitude is how far the via must move so its hole clears the pad edge:
``drill / 2`` plus the signed distance of the via centre into the pad.

Exempt: the whole rule when the policy allows via-in-pad; filled and capped vias under the policy
``filled_capped_only``; microvias (parameter); exposed / thermal pads (parameter); pairs on different nets
(a short, which the DRC reports; listed as unknown here).

A part or pin may be marked ``required`` (from its datasheet, with a citation): its vias then pass and are
listed as allowed. When the board's policy cannot make such a via (forbidden, or filled and capped only and
the via is not), that is one finding per pad.

Vias are copper and do not move with a placement move, but the pads do: ``delta_cost`` recomputes the
pads of the moved footprints against the fixed vias, so a move that slides a pad over a via, or off it,
changes the count and the magnitude exactly as a full evaluation would.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from fractions import Fraction
from statistics import median_low
from typing import Any

import numpy as np

from copperlint.copper.kernels import point_segment_dist2
from copperlint.core.geometry import pad_polygon_on_board, point_in
from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Pad,
    PadKind,
    Placement,
    Polygon,
    Routing,
    Via,
    ViaKind,
)
from copperlint.core.units import Nm, div_round, nm_to_mm
from copperlint.rules.allowance import allowance_specs, resolve_allowances
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.params import part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY, load_catalog

POLICIES = ("fab", "forbidden", "allowed", "filled_capped_only")

PARAMS: Mapping[str, Param] = {
    "policy": Param(
        "fab",
        "none",
        "fab profile via_in_pad.policy; 'forbidden' when the profile has none",
        choices=POLICIES,
        keys=frozenset({"part"}),
    ),
    "allow_microvia": Param(
        True, "none", "IPC-2226: a microvia in the pad is the design intent of HDI Type III and above"
    ),
    "exempt_thermal_pads": Param(
        True,
        "none",
        "provisional default: common fab practice for thermal vias under an exposed pad",
        keys=frozenset({"part"}),
    ),
    "ep_area_factor": Param(4.0, "ratio", "provisional default", minimum=1.0),
    "required": Param(
        False,
        "none",
        "via-in-pad required by the part's datasheet; an approved limit with a citation sets it",
        keys=frozenset({"part", "pin"}),
        board=False,
    ),
}

_EP_FUNCTION = re.compile(r"^(EP|PAD|THERMAL|GND|VSS)", re.IGNORECASE)
_FALLBACK_LAYERS = ("F.Cu", "B.Cu")
_SWAP = {"F.Cu": "B.Cu", "B.Cu": "F.Cu"}


# --------------------------------------------------------------------------- exact geometry


def _round_sqrt(x: Fraction) -> int:
    """``sqrt(x)`` rounded half to even (``x >= 0``)."""
    n, d = x.numerator, x.denominator
    k = math.isqrt(n // d)
    lhs, rhs = 4 * n, (2 * k + 1) ** 2 * d
    if lhs > rhs or (lhs == rhs and k & 1):
        k += 1
    return k


def _nearest_on_ring(
    p: tuple[int, int], pts: Sequence[tuple[int, int]]
) -> tuple[Fraction, Fraction, Fraction]:
    """Squared distance from ``p`` to the ring and the nearest boundary point (first edge wins a tie)."""
    best: Fraction | None = None
    bq = (Fraction(0), Fraction(0))
    n = len(pts)
    for k in range(n):
        a, b = pts[k], pts[(k + 1) % n]
        d2 = point_segment_dist2(p, a, b)
        if best is None or d2 < best:
            best = d2
            abx, aby = b[0] - a[0], b[1] - a[1]
            den = abx * abx + aby * aby
            t = Fraction(0) if den == 0 else Fraction((p[0] - a[0]) * abx + (p[1] - a[1]) * aby, den)
            t = min(max(t, Fraction(0)), Fraction(1))
            bq = (a[0] + t * abx, a[1] + t * aby)
    assert best is not None
    return best, bq[0], bq[1]


@dataclass(frozen=True, slots=True)
class Hit:
    """One via hole overlapping one pad."""

    via: int
    pad: int
    magnitude: Nm
    to: tuple[int, int]
    """A point where the via hole would clear the pad outline (on the line from the nearest edge point)."""


def _hole_overlap(via: Via, poly: Polygon) -> tuple[Nm, tuple[int, int]] | None:
    """``(magnitude, clear point)`` when the drill disc overlaps the outline (positive area), else None."""
    pts = [(int(a), int(b)) for a, b in poly.pts.tolist()]
    r = Fraction(via.drill, 2)
    cx, cy = via.at
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if cx + r <= min(xs) or cx - r >= max(xs) or cy + r <= min(ys) or cy - r >= max(ys):
        return None
    where = point_in(via.at, poly)
    d2, qx, qy = _nearest_on_ring(via.at, pts)
    if where < 0 and d2 >= r * r:
        return None
    d = _round_sqrt(d2)
    inside = where >= 0
    mag = max(1, div_round(via.drill + 2 * d if inside else via.drill - 2 * d, 2))
    # clear point: from the nearest edge point, a hole radius further out, away from the pad
    vx, vy = (qx - cx, qy - cy) if inside else (cx - qx, cy - qy)
    if vx == 0 and vy == 0:  # centre on the edge: leave through the side the pad centre is not on
        mx = Fraction(sum(xs), len(xs))
        my = Fraction(sum(ys), len(ys))
        vx, vy = qx - mx, qy - my
        if vx == 0 and vy == 0:
            return mag, (cx, cy)
    with localcontext() as c:
        c.prec = 40
        norm = (Decimal(vx.numerator) / Decimal(vx.denominator)) ** 2
        norm += (Decimal(vy.numerator) / Decimal(vy.denominator)) ** 2
        norm = norm.sqrt()
        scale = Decimal(r.numerator) / Decimal(r.denominator) / norm
        tx = (
            Decimal(qx.numerator) / Decimal(qx.denominator)
            + Decimal(vx.numerator) / Decimal(vx.denominator) * scale
        )
        ty = (
            Decimal(qy.numerator) / Decimal(qy.denominator)
            + Decimal(vy.numerator) / Decimal(vy.denominator) * scale
        )
        to = (int(tx.to_integral_value("ROUND_HALF_EVEN")), int(ty.to_integral_value("ROUND_HALF_EVEN")))
    return mag, to


# --------------------------------------------------------------------------- pad classification


def _courtyard_diagonal(fp: Footprint) -> int:
    polys = fp.courtyard_mount
    if polys:
        lo = np.min([p.pts.min(axis=0) for p in polys], axis=0)
        hi = np.max([p.pts.max(axis=0) for p in polys], axis=0)
    else:
        corners = [
            (pad.at[0] + s * pad.size[0] // 2, pad.at[1] + t * pad.size[1] // 2)
            for pad in fp.pads
            for s in (-1, 1)
            for t in (-1, 1)
        ]
        if not corners:
            return 0
        lo = np.array([min(c[0] for c in corners), min(c[1] for c in corners)])
        hi = np.array([max(c[0] for c in corners), max(c[1] for c in corners)])
    return _round_sqrt(Fraction(int(hi[0] - lo[0]) ** 2 + int(hi[1] - lo[1]) ** 2))


def exposed_pads(fp: Footprint, area_factor: float) -> frozenset[int]:
    """Indices of the exposed / thermal pads: by area and position, or by number and pin function."""
    smd = [i for i, p in enumerate(fp.pads) if p.kind in (PadKind.SMD, PadKind.CONNECT)]
    if not smd:
        return frozenset()
    areas = [fp.pads[i].size[0] * fp.pads[i].size[1] for i in smd]
    med = median_low(areas)
    diag = _courtyard_diagonal(fp)
    out: set[int] = set()
    numbers = {p.number for p in fp.pads if p.number.isdigit()}
    nums = sorted(int(n) for n in numbers)
    ep_number = str(nums[-1]) if len(nums) >= 2 and nums == list(range(1, len(nums) + 1)) else None
    for i in smd:
        pad = fp.pads[i]
        by_size = (
            areas[smd.index(i)] >= area_factor * med
            and diag > 0
            and 10 * _round_sqrt(Fraction(pad.at[0] ** 2 + pad.at[1] ** 2)) <= diag
        )
        by_name = pad.number in ("", "EP") or (
            ep_number is not None and pad.number == ep_number and _EP_FUNCTION.match(pad.pinfunction or "")
        )
        if by_size or by_name:
            out.add(i)
    return frozenset(out)


def pad_layers(pad: Pad, side: int, copper: Sequence[str]) -> frozenset[str]:
    out: set[str] = set()
    for name in pad.layers:
        if name == "*.Cu":
            out.update(copper)
        elif name.endswith(".Cu"):
            out.add(_SWAP.get(name, name) if side == 1 else name)
    return frozenset(out & set(copper))


def via_layers(via: Via, copper: Sequence[str]) -> frozenset[str]:
    try:
        a, b = copper.index(via.layers[0]), copper.index(via.layers[1])
    except ValueError:
        return frozenset()
    lo, hi = min(a, b), max(a, b)
    return frozenset(copper[lo : hi + 1])


# --------------------------------------------------------------------------- state


@dataclass(frozen=True, eq=False)
class ViaPadState(RuleState):
    fps: tuple[Footprint, ...]
    pose: tuple[tuple[int, int, int, int], ...]
    vias: tuple[Via, ...]
    """Vias that count at all (policy, protection and microvia exemptions applied)."""
    via_index: tuple[int, ...]
    """Position of each counted via in ``Routing.vias``."""
    via_span: tuple[frozenset[str], ...]
    via_xy: np.ndarray  # type: ignore[type-arg]
    via_r: np.ndarray  # type: ignore[type-arg]
    copper: tuple[str, ...]
    exposed: tuple[frozenset[int], ...]
    exempt_row: tuple[bool, ...]
    """Per footprint row: exposed / thermal pads are exempt."""
    per_row: tuple[tuple[int, int], ...]
    """Cached ``(count, magnitude)`` of each row at its current pose."""
    policy_row: tuple[str, ...] = ()
    """Per footprint row: the resolved policy (``forbidden``, ``allowed`` or ``filled_capped_only``)."""
    policy_ref: tuple[Limit, ...] = ()
    """Per footprint row: where its policy came from."""
    protected: tuple[bool, ...] = ()
    """Per via in ``vias``: filled and capped."""
    n_counted: int = 0
    """Vias that count under the board-wide policy (the instance count)."""
    board_policy: str = "forbidden"
    required: tuple[Mapping[int, Limit], ...] = ()
    """Per footprint row: pads that require via-in-pad, with the limit that says so."""


def _policy(ctx: RuleContext, chosen: str | None = None) -> str:
    chosen = str(ctx.param("policy", PARAMS)) if chosen is None else chosen
    if chosen != "fab":
        return chosen
    found = ctx.fab_text(
        "via_in_pad_policy",
        "via_in_pad.policy",
        default="forbidden",
        default_source="no via-in-pad policy in the fab profile; treated as forbidden",
    )
    return found if found in POLICIES[1:] else "forbidden"


def _copper_layers(static: BoardStatic) -> tuple[str, ...]:
    return static.stackup.copper_layers or _FALLBACK_LAYERS


def _build(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    ctx: RuleContext,
    intent: Mapping[str, Any] | None = None,
) -> ViaPadState:
    ctx = with_overrides(ctx, static, intent or {}, PARAMS)
    policy = _policy(ctx)
    allow_micro = bool(ctx.param("allow_microvia", PARAMS))
    copper = _copper_layers(static)
    policy_refs = tuple(ctx.limit_for("policy", PARAMS, (part_key(fp),)) for fp in static.footprints)
    named = {str(r.value) for r in policy_refs}
    by_name = {name: _policy(ctx, name) for name in sorted(named)}
    policy_row = tuple(by_name[str(r.value)] for r in policy_refs)
    thermal_row = tuple(
        bool(ctx.limit_for("exempt_thermal_pads", PARAMS, (part_key(fp),)).value) for fp in static.footprints
    )
    # every via some footprint's policy could count; each row filters them again by its own policy
    in_use = {policy, *policy_row}
    counted: list[Via] = []
    index: list[int] = []
    protected: list[bool] = []
    n_counted = 0
    unknown_protection = False
    if in_use != {"allowed"}:
        for k, v in enumerate(routing.vias):
            if allow_micro and v.kind is ViaKind.MICRO:
                continue
            safe = False
            if "filled_capped_only" in in_use:
                if v.filling is None or v.capping is None:
                    unknown_protection = True
                elif v.filling and v.capping:
                    safe = True
            counted.append(v)
            index.append(k)
            protected.append(safe)
            if policy == "forbidden" or (policy == "filled_capped_only" and not safe):
                n_counted += 1
    if unknown_protection:
        ctx.unknown(
            "VIA-IN-PAD:via_protection_unknown", "via fill / cap not in the file; treated as not filled"
        )
    factor = float(ctx.param("ep_area_factor", PARAMS))
    exposed = tuple(exposed_pads(fp, factor) for fp in static.footprints)
    pose = tuple(
        (int(x), int(y), int(r), int(s))
        for x, y, r, s in zip(
            placement.x.tolist(),
            placement.y.tolist(),
            placement.rot.tolist(),
            placement.side.tolist(),
            strict=True,
        )
    )
    state = ViaPadState(
        static.footprints,
        pose,
        tuple(counted),
        tuple(index),
        tuple(via_layers(v, copper) for v in counted),
        np.array([v.at for v in counted], dtype=np.int64).reshape(-1, 2),
        np.array([v.drill for v in counted], dtype=np.int64),
        copper,
        exposed,
        thermal_row,
        (),
        policy_row,
        policy_refs,
        tuple(protected),
        n_counted,
        policy,
        tuple(_required_pads(ctx, fp) for fp in static.footprints),
    )
    rows = tuple(_row_total(state, r, pose[r]) for r in range(len(pose)))
    return replace(state, per_row=rows)


def _required_pads(ctx: RuleContext, fp: Footprint) -> dict[int, Limit]:
    out: dict[int, Limit] = {}
    for i, pad in enumerate(fp.pads):
        if pad.kind not in (PadKind.SMD, PadKind.CONNECT):
            continue
        keys = ((pin_key(fp, i),) if pad.number else ()) + (part_key(fp),)
        lim = ctx.limit_for("required", PARAMS, keys)
        if not lim.value:
            continue
        if not lim.cited:
            ctx.unknown(
                "VIA-IN-PAD:required_uncited",
                f"{lim.entry}: a required via-in-pad needs a citation; not applied",
                (fp.ref,),
                (fp.key,),
            )
            continue
        out[i] = lim
    return out


@dataclass(frozen=True, slots=True)
class _Seen:
    hit: Hit
    mismatch: bool
    counts: bool
    """A finding under the pad's own policy (on a required pad, one the requirement lets pass)."""
    blocked: bool
    """A required pad whose via the board's policy cannot make."""


def _row_hits(state: ViaPadState, row: int, pose: tuple[int, int, int, int]) -> list[_Seen]:
    """Hits of footprint ``row`` at ``pose``, sorted by (via, pad)."""
    fp = state.fps[row]
    out: list[_Seen] = []
    if not state.vias:
        return out
    for pi, pad in enumerate(fp.pads):
        if pad.kind not in (PadKind.SMD, PadKind.CONNECT):
            continue
        exempt = state.exempt_row[row] and pi in state.exposed[row]
        required = pi in state.required[row]
        if exempt and not required:
            continue
        layers = pad_layers(pad, pose[3], state.copper)
        if not layers:
            continue
        poly = pad_polygon_on_board(pad, *pose)
        lo = poly.pts.min(axis=0)
        hi = poly.pts.max(axis=0)
        r = state.via_r // 2 + 1
        near = np.nonzero(
            (state.via_xy[:, 0] + r > lo[0])
            & (state.via_xy[:, 0] - r < hi[0])
            & (state.via_xy[:, 1] + r > lo[1])
            & (state.via_xy[:, 1] - r < hi[1])
        )[0]
        policy = state.policy_row[row]
        for k in near.tolist():
            passes = policy == "allowed" or (policy == "filled_capped_only" and state.protected[k])
            board = state.board_policy
            blocked = required and (
                board == "forbidden" or (board == "filled_capped_only" and not state.protected[k])
            )
            counts = not exempt and not passes
            if not counts and not blocked:
                continue
            if not (state.via_span[k] & layers):
                continue
            found = _hole_overlap(state.vias[k], poly)
            if found is None:
                continue
            mismatch = state.vias[k].net != pad.net
            out.append(_Seen(Hit(state.via_index[k], pi, found[0], found[1]), mismatch, counts, blocked))
    out.sort(key=lambda t: (t.hit.via, t.hit.pad))
    return out


def _row_total(state: ViaPadState, row: int, pose: tuple[int, int, int, int]) -> tuple[int, int]:
    seen = [s for s in _row_hits(state, row, pose) if not s.mismatch]
    live = [s.hit for s in seen if s.counts and s.hit.pad not in state.required[row]]
    pads = state.fps[row].pads
    blocked = {pads[s.hit.pad].number or f"#{s.hit.pad}" for s in seen if s.blocked}
    return len(live) + len(blocked), sum(h.magnitude for h in live)


def _violation(static: BoardStatic, routing: Routing, state: ViaPadState, row: int, hit: Hit) -> Violation:
    fp = static.footprints[row]
    pose = state.pose[row]
    via = routing.vias[hit.via]
    pad = fp.pads[hit.pad]
    vid = via.uuid or f"via#{hit.via}"
    dup = sum(1 for p in fp.pads if p.number == pad.number) > 1
    pad_id = f"{fp.key}:{pad.number}" + (f"#{hit.pad}" if dup else "")
    layers = pad_layers(pad, pose[3], state.copper)
    keys = ((pin_key(fp, hit.pad).text(),) if pad.number else ()) + (part_key(fp).text(),)
    return Violation(
        "VIA-IN-PAD",
        (fp.key,),
        (fp.ref,),
        f"via:{vid}|pad:{pad_id}",
        hit.magnitude,
        0,
        "mm",
        via.at,
        magnitude=hit.magnitude,
        limit_ref=state.policy_ref[row],
        side="bottom" if "B.Cu" in layers and "F.Cu" not in layers else "top",
        nets=(via.net,) if via.net else (),
        pins=(f"{fp.ref}.{pad.number}",),
        extra={
            "via": vid,
            "drill": via.drill,
            "to_x": hit.to[0],
            "to_y": hit.to[1],
            "origin_x": static.origin[0],
            "origin_y": static.origin[1],
            "pad_number": pad.number,
            "policy": state.policy_row[row],
            "allow_keys": keys,
        },
    )


def _cited_text(intent: Mapping[str, Any], entry: str | None) -> str:
    limits: list[Mapping[str, Any]] = intent.get("limits") or []
    for e in limits:
        if f"limits/{e.get('id')}" != entry:
            continue
        citations: list[Mapping[str, Any]] = e.get("citations") or []
        for c in citations:
            where = str(c.get("doc") or c.get("ref_text") or "")
            page = f" page {c['page']}" if c.get("page") is not None else ""
            return f"{where}{page}".strip()
    return ""


# --------------------------------------------------------------------------- rule


class ViaInPad:
    id = "VIA-IN-PAD"
    tier: Tier = "HARD"
    version = 1
    default_priority: Priority | None = None
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"vias"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        state = _build(static, placement, routing, ctx, intent)
        out: list[Violation] = []
        for row, fp in enumerate(static.footprints):
            blocked: dict[str, Hit] = {}
            for s in _row_hits(state, row, state.pose[row]):
                pad = fp.pads[s.hit.pad]
                if s.mismatch:
                    net = routing.vias[s.hit.via].net
                    ctx.unknown(
                        "VIA-IN-PAD:net_mismatch",
                        f"via on {net!r} overlaps pad {fp.ref}.{pad.number} on {pad.net!r}",
                        (fp.ref,),
                        (fp.key,),
                    )
                    continue
                if s.blocked:
                    blocked.setdefault(pad.number or f"#{s.hit.pad}", s.hit)
                if s.counts and s.hit.pad not in state.required[row]:
                    out.append(_violation(static, routing, state, row, s.hit))
            for name, hit in sorted(blocked.items()):
                lim = state.required[row][hit.pad]
                via = routing.vias[hit.via]
                number = fp.pads[hit.pad].number
                out.append(
                    Violation(
                        self.id,
                        (fp.key,),
                        (fp.ref,),
                        f"requires:{fp.key}#{name.lstrip('#')}",
                        0,
                        0,
                        "mm",
                        via.at,
                        magnitude=0,
                        limit_ref=lim,
                        nets=(via.net,) if via.net else (),
                        pins=(f"{fp.ref}.{number}",),
                        extra={
                            "allow_keys": (),  # the conflict itself cannot be allowed
                            "requires": lim.entry,
                            "cited_text": _cited_text(intent, lim.entry),
                            "pad_number": number,
                            "policy": state.board_policy,
                        },
                    )
                )
        out.sort(key=lambda v: (v.discriminator, v.ids))
        return out

    def required_instances(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[tuple[Violation, str, bool]]:
        state = _build(static, placement, routing, ctx, intent)
        out: list[tuple[Violation, str, bool]] = []
        for row in range(len(static.footprints)):
            for s in _row_hits(state, row, state.pose[row]):
                lim = state.required[row].get(s.hit.pad)
                if lim is None or s.mismatch or not s.counts:
                    continue
                out.append((_violation(static, routing, state, row, s.hit), str(lim.entry), lim.cited))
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
        """Instances are the counted vias (not exempt by policy, protection or microvia type)."""
        state = _build(static, placement, routing, ctx, intent)
        return state.n_counted, len({v.extra["via"] for v in violations if "via" in v.extra})

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return _build(static, placement, routing, ctx, intent)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, ViaPadState)
        count = mag = 0
        for k, row in enumerate(move.rows):
            new = _row_total(state, row, (move.x[k], move.y[k], move.rot[k], move.side[k]))
            old = state.per_row[row]
            count += new[0] - old[0]
            mag += new[1] - old[1]
        return Delta(count, mag, 0.0)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, ViaPadState)
        pose = list(state.pose)
        rows = list(state.per_row)
        for k, row in enumerate(move.rows):
            pose[row] = (move.x[k], move.y[k], move.rot[k], move.side[k])
        for row in move.rows:
            rows[row] = _row_total(state, row, pose[row])
        return replace(state, pose=tuple(pose), per_row=tuple(rows))

    def hint(self, v: Violation) -> str:
        if "requires" in v.extra:
            cited = f" ({v.extra['cited_text']})" if v.extra["cited_text"] else ""
            return (
                f"{v.refs[0]} pad {v.extra['pad_number']} requires via-in-pad by "
                f"{v.extra['requires']}{cited}, "
                f"and the board's via-in-pad policy is {v.extra['policy']}. Choose a fab profile that offers "
                "via-in-pad filled and capped (IPC-4761 type VII), or fill and cap these vias."
            )
        x, y = v.at[0] + int(v.extra["origin_x"]), v.at[1] + int(v.extra["origin_y"])  # KiCad board frame
        drill = nm_to_mm(int(v.extra["drill"]))
        inside = nm_to_mm(int(v.measured))
        base = (
            f"Via ({nm_to_mm(x):.2f}, {nm_to_mm(y):.2f}) drill {drill:.2f} mm overlaps {v.refs[0]} pad "
            f"{v.extra['pad_number']} by {inside:.3f} mm; "
        )
        if v.extra["policy"] == "filled_capped_only":
            return base + "the fab policy allows via-in-pad only for filled and capped vias."
        return base + "the fab policy forbids via-in-pad."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if "requires" in v.extra:
            return []
        return [
            FixAction(
                "move_via",
                {
                    "uuid": str(v.extra["via"]),
                    "x_mm": nm_to_mm(int(v.extra["to_x"]) + int(v.extra["origin_x"])),
                    "y_mm": nm_to_mm(int(v.extra["to_y"]) + int(v.extra["origin_y"])),
                },
            )
        ]


def allowed_via_in_pad(
    static: BoardStatic, intent: Mapping[str, Any], fab: Mapping[str, Any]
) -> frozenset[InstanceKey]:
    """Pin keys of the pads a new via may sit in by a person's decision (for a router): pads with an
    approved allowance, and pads that require via-in-pad unless the board's policy forbids it."""
    allowances = resolve_allowances(static, intent, allowance_specs(load_catalog()))
    ctx = with_overrides(RuleContext("VIA-IN-PAD", 1.0, fab), static, intent, PARAMS)
    makeable = _policy(ctx) != "forbidden"
    out: set[InstanceKey] = set()
    for fp in static.footprints:
        required = _required_pads(ctx, fp) if makeable else {}
        for i, pad in enumerate(fp.pads):
            if not pad.number or pad.kind not in (PadKind.SMD, PadKind.CONNECT):
                continue
            key = pin_key(fp, i)
            if i in required or allowances.find("VIA-IN-PAD", (key.text(), part_key(fp).text())):
                out.add(key)
    return frozenset(out)


REGISTRY.register(ViaInPad())
