"""PROX-DECAP: decoupling capacitors close to the power pins they serve.

Per supply net, the decoupling capacitors from the board facts are assigned to the power pins on that net
with an exact integer minimum-cost assignment (one capacitor per pin where there are enough capacitors,
spare capacitors scored against their nearest pin). A pair whose pad-centre distance exceeds its limit is
one violation. The lint reports only the part above the limit. The small slope below the limit that keeps
a placer pulling parts closer is exposed separately as ``shaping``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from copperlint.core.geometry import dist, through_board
from copperlint.core.model import BoardStatic, Footprint, PadKind, Placement, Routing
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
from copperlint.rules.builtin import _prox as px
from copperlint.rules.params import net_key, pair_key, part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PROX-DECAP"

_KEYS: frozenset[KeyKind] = frozenset({"pair", "pin", "part", "net"})

PARAMS: Mapping[str, Param] = {
    "epsilon": Param(
        px.EPSILON,
        "ratio",
        "slope of the below-limit gradient, solver shaping only; provisional default",
        minimum=0.0,
    ),
    "max_distance_hs_mm": Param(
        1.5,
        "mm",
        "provisional default for parts on high-speed or clock nets; owner-set, to be replaced by a "
        "corpus percentile",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_distance_mm": Param(
        5.0,
        "mm",
        "99th percentile of the assigned same-side capacitor to supply pin distances of packages other than "
        "ball or land grids: median 2.23 mm, 95th percentile 4.13 mm, 99th 4.98 mm, largest 5.76 mm, "
        "n = 153 on 12 public boards (a lower limit fires on the tail of human placements by construction: "
        "4.5 mm fired on 6 of 153, 4 of them within 0.5 mm of the limit and next to their IC); the cited "
        "ceiling is 6 mm (Microchip PIC16(L)F18425/45 data sheet, section 2.2.1)",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "reach_mm": Param(
        px.DECAP_REACH_MM,
        "mm",
        "a capacitor is a decoupling capacitor of a pin only within this pad-centre distance; the "
        "largest same-side distance of the corpus sample is 5.76 mm, n = 120 (the sample cut itself "
        "is 6 mm), and farther capacitors are bulk, input or output capacitors; a capacitor with no "
        "pin in reach is listed as unknown, not as a violation",
        minimum=0.0,
    ),
    "max_distance_array_mm": Param(
        5.5,
        "mm",
        "same-side capacitors of ball or land grid packages (BGA, LGA, WLCSP), whose supply balls lie under "
        "the body and are reached from outside it: median 4.11 mm, 95th percentile 4.97 mm, largest 5.35 mm, "
        "n = 14 on 12 public boards, against a median of 2.23 mm for every other package (n = 153); "
        "kept below the cited 6 mm ceiling (Microchip PIC16(L)F18425/45 data sheet, section 2.2.1)",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_distance_through_array_mm": Param(
        5.0,
        "mm",
        "capacitor on the opposite side of a ball or land grid package, measured through the board: 3.79 "
        "and 4.55 mm on the one public board with such parts (n = 2, 1.6 mm of it is the board); "
        "provisional, must stay at or below the cited 6 mm ceiling",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_distance_through_mm": Param(
        3.0,
        "mm",
        "provisional default for a capacitor on the opposite side, measured through the board; must stay "
        "at or below 6 mm, the bound cited for other-layer capacitors reached through a via "
        "(Microchip PIC16(L)F18425/45 data sheet, section 2.2.1)",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
}

_DEFAULT_CLEARANCE_MM = 0.2
_ARRAY_MIN_INTERIOR_SHARE = 0.25
_ARRAY_RING_MM = 1.0


def is_grid_array(fp: Footprint) -> bool:
    """A ball or land grid package: at least a quarter of its numbered surface pads lie inside the pad area,
    more than 1 mm from its edge. Leadless packages with a split thermal pad or a ground grid stay below
    0.25 (0.01 to 0.24 on 20 public footprint types); ball and land grids reach 0.28 to 0.97."""
    pads = [p for p in fp.pads if p.kind is PadKind.SMD and p.number]
    if len(pads) < 16:
        return False
    xs = [p.at[0] for p in pads]
    ys = [p.at[1] for p in pads]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    ring = mm_to_nm(_ARRAY_RING_MM)
    inner = sum(1 for p in pads if x0 + ring < p.at[0] < x1 - ring and y0 + ring < p.at[1] < y1 - ring)
    return inner >= _ARRAY_MIN_INTERIOR_SHARE * len(pads)


@dataclass(frozen=True, slots=True)
class _Cap:
    row: int
    pad: int
    eligible: tuple[int, ...]
    """Indices into the net's ``pins`` this capacitor may serve (empty for a fixed pair's capacitor)."""
    radius: int
    entry: str | None


@dataclass(frozen=True, slots=True)
class _Lim:
    limit: Limit
    nm: int


@dataclass(frozen=True, slots=True)
class _Lims:
    """The limits of one (capacitor, pin) pair for each variant the placement can select."""

    default: _Lim
    hs: _Lim
    through: _Lim
    """Each already holds the grid-array variant when the pin belongs to a grid-array package."""


@dataclass(frozen=True, slots=True)
class _Pin:
    row: int
    pad: int
    hs: bool
    radius: int
    array: bool = False
    """The pin belongs to a grid-array package (balls or lands under the body)."""


@dataclass(frozen=True, slots=True)
class _Net:
    name: str
    caps: tuple[_Cap, ...]
    pins: tuple[_Pin, ...]
    reachable: tuple[int, ...]
    """Indices into ``pins`` that at least one pooled capacitor may serve, in pin order."""
    fixed: tuple[tuple[_Cap, _Pin], ...]


@dataclass(frozen=True, slots=True)
class _Pair:
    cap: _Cap
    pin: _Pin
    d: int
    limit: int


@dataclass(frozen=True, slots=True)
class _Result:
    pairs: tuple[_Pair, ...]
    cost: float
    shaping: float
    out_of_reach: tuple[_Cap, ...] = ()
    """Capacitors with no eligible pin within reach: not scored by the lint, kept in the solver term."""


@dataclass(frozen=True)
class _Model:
    epsilon: float
    reach: int
    fps: tuple[Footprint, ...]
    thickness: int
    via_forbidden: bool
    nets: tuple[_Net, ...]
    row_nets: Mapping[int, tuple[int, ...]]
    lims: Mapping[tuple[int, int, int, int], _Lims]


Entry = tuple[int, int, int]
"""``(assignment cost, distance, limit)`` of one capacitor / pin pair."""


@dataclass(frozen=True, slots=True)
class _Table:
    """What a solve of one supply net computed, kept so that the next solve repeats only what changed."""

    entries: Mapping[tuple[int, int], Entry]
    """Every eligible (capacitor index, pin index) pair of the net."""
    signature: tuple[tuple[int, tuple[tuple[int, Entry], ...]], ...]
    """The assignment input: the capacitors in reach and, for each, its entries within reach. Equal
    signatures give the same assignment, so the assignment is not solved again."""
    assigned: tuple[_Pair, ...]
    """Pairs of the pooled capacitors from the assignment."""


@dataclass(frozen=True)
class _State(RuleState):
    model: _Model
    poses: px.Poses
    results: tuple[_Result, ...]
    weight: float
    tables: tuple[_Table, ...]
    memo: list[tuple[tuple[Any, ...], dict[int, tuple[_Result, _Table]]]] = field(default_factory=lambda: [])
    """One slot: the last move priced against this state and its re-solved nets. The delta, the shaping
    term and the apply of one candidate share it."""


# --------------------------------------------------------------------------- model


def _pad_radius_nm(pad_min_size: int, clearance: int, via: int) -> int:
    """Half of ``min pad size + 2 * clearance + via diameter``: the land a via beside the pad reserves."""
    return div_round(pad_min_size + 2 * clearance + via, 2)


def _build(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> _Model:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    fps = static.footprints
    facts = ctx.facts
    resolver = px.Resolver(static, intent)
    policy = px.as_map(ctx.fab.get("via_in_pad")).get("policy")
    forbidden = policy == "forbidden"
    clearance = via = 0
    if forbidden:
        c_mm = ctx.fab_value(
            "min_clearance", unit="mm", default=_DEFAULT_CLEARANCE_MM, default_source="rule default"
        )
        drill = ctx.fab_value("min_via_drill", unit="mm", default=0.3, default_source="rule default")
        ring = ctx.fab_value("min_annular_ring", unit="mm", default=0.15, default_source="rule default")
        # defaults give a 0.6 mm via land when the profile has no values
        clearance = mm_to_nm(c_mm)
        via = mm_to_nm(drill + 2 * ring)

    hs_nets: set[str] = set()
    for nc in px.as_list(intent.get("net_classes")):
        cls = px.as_map(nc)
        if cls.get("status") == "approved" and cls.get("kind") in ("high_speed", "clock"):
            hs_nets.update(str(n) for n in px.as_list(cls.get("nets")))

    def pad_radius(row: int, pad: int) -> int:
        if not forbidden:
            return 0
        return _pad_radius_nm(min(fps[row].pads[pad].size), clearance, via)

    def is_array(row: int) -> bool:
        return is_grid_array(fps[row])

    def is_hs(row: int) -> bool:
        return any(p.net in hs_nets for p in fps[row].pads)

    def make_cap(row: int, pad: int, eligible: tuple[int, ...], entry: Mapping[str, Any] | None) -> _Cap:
        return _Cap(
            row,
            pad,
            eligible,
            pad_radius(row, pad),
            str(entry["id"]) if entry is not None and "id" in entry else None,
        )

    lims: dict[tuple[int, int, int, int], _Lims] = {}

    def add_limits(cap: _Cap, pin: _Pin, supply: str) -> None:
        slot = (cap.row, cap.pad, pin.row, pin.pad)
        if slot in lims:
            return
        c_fp, i_fp = fps[cap.row], fps[pin.row]
        i_pin = pin_key(i_fp, pin.pad)
        keys: tuple[InstanceKey, ...] = (
            pair_key(part_key(c_fp), i_pin),
            pair_key(part_key(c_fp), part_key(i_fp)),
            i_pin,
            part_key(c_fp),
            part_key(i_fp),
            net_key(supply),
        )
        base = ctx.limit_for("max_distance_mm", PARAMS, keys)

        def variant(name: str) -> _Lim:
            got = ctx.limit_for(name, PARAMS, keys)
            # an explicit statement about this pair beats the split by side and by net speed
            chosen = base if got.layer != "instance" and base.layer == "instance" else got
            return _Lim(chosen, mm_to_nm(float(chosen.value)))

        lims[slot] = _Lims(
            variant("max_distance_array_mm") if pin.array else _Lim(base, mm_to_nm(float(base.value))),
            variant("max_distance_hs_mm"),
            variant("max_distance_through_array_mm" if pin.array else "max_distance_through_mm"),
        )

    entries = px.approved_entries(intent, RULE_ID)
    fixed_caps: set[int] = set()
    fixed_pins: set[tuple[int, int]] = set()
    fixed_by_net: dict[str, list[tuple[_Cap, _Pin]]] = {}
    cap_entry: dict[int, Mapping[str, Any]] = {}
    cap_target_row: dict[int, int] = {}

    for entry in entries:
        cap_row = resolver.row_of_token(str(entry.get("component", "")))
        if cap_row is None:
            ctx.unknown("other", f"intent entry {entry.get('id')}: component not found")
            continue
        target = entry.get("target")
        t_row: int | None = None
        t_pin: str | None = None
        if isinstance(target, Mapping):
            t_row = resolver.row_of_token(str(target.get("ref", "")))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            raw_pin = target.get("pin")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            t_pin = str(raw_pin) if raw_pin is not None else None  # pyright: ignore[reportUnknownArgumentType]
            if t_row is None:
                ctx.unknown("other", f"intent entry {entry.get('id')}: target not found")
                continue
        if t_pin is None:
            if cap_row not in cap_entry:
                cap_entry[cap_row] = entry
                if t_row is not None:
                    cap_target_row[cap_row] = t_row
            continue
        assert t_row is not None
        pin_idx = px.pad_by_token(fps[t_row], t_pin)
        net = fps[t_row].pads[pin_idx].net if pin_idx is not None else None
        if pin_idx is None or net is None:
            ctx.unknown("other", f"intent entry {entry.get('id')}: target pin not found or unnetted")
            continue
        cap_pads = px.pads_on_net(fps[cap_row], net)
        if not cap_pads:
            ctx.unknown("other", f"intent entry {entry.get('id')}: component has no pad on {net}")
            continue
        if cap_row in fixed_caps or (t_row, pin_idx) in fixed_pins:
            continue
        fixed_caps.add(cap_row)
        fixed_pins.add((t_row, pin_idx))
        fixed_by_net.setdefault(net, []).append(
            (
                make_cap(cap_row, cap_pads[0], (), entry),
                _Pin(t_row, pin_idx, is_hs(t_row), pad_radius(t_row, pin_idx), is_array(t_row)),
            )
        )

    # pooled capacitors per supply net, from the facts
    pooled: dict[str, list[tuple[int, int, list[tuple[int, int]]]]] = {}
    for cand in px.as_list(facts.get("decap_candidates")):
        if cand.get("class") != "decap":
            continue
        supply = str(cand["nets"][0])
        row = resolver.row_of_id(str(cand["component"]["id"]))
        if row is None:
            ctx.unknown("other", f"decap candidate {cand['component']['ref']} not on the board")
            continue
        if row in fixed_caps:
            continue
        pads = px.pads_on_net(fps[row], supply)
        if not pads:
            ctx.unknown("other", f"decap candidate {fps[row].ref} has no pad on {supply}", (fps[row].ref,))
            continue
        pins: list[tuple[int, int]] = []
        for pin in px.as_list(cand.get("pins")):
            p_row = resolver.row_of_id(str(pin["id"]))
            p_pad = px.pad_by_number(fps[p_row], str(pin["pad"])) if p_row is not None else None
            if p_row is None or p_pad is None:
                ctx.unknown("other", f"power pin {pin.get('ref')}.{pin.get('pad')} not on the board")
                continue
            if (p_row, p_pad) not in fixed_pins:
                pins.append((p_row, p_pad))
        pooled.setdefault(supply, []).append((row, pads[0], pins))

    nets: list[_Net] = []
    for name in sorted(set(pooled) | set(fixed_by_net)):
        rows = sorted(pooled.get(name, []), key=lambda t: t[0])
        pin_set = sorted({p for _, _, ps in rows for p in ps})
        caps: list[_Cap] = []
        eligible_pins: set[int] = set()
        for row, pad, ps in rows:
            allowed = [p for p in ps if cap_target_row.get(row, p[0]) == p[0]]
            idx = tuple(pin_set.index(p) for p in sorted(set(allowed)))
            if not idx:
                ctx.unknown("other", f"{fps[row].ref}: no eligible power pin", (fps[row].ref,))
                continue
            eligible_pins.update(idx)
            caps.append(make_cap(row, pad, idx, cap_entry.get(row)))
        pins_out = tuple(_Pin(r, p, is_hs(r), pad_radius(r, p), is_array(r)) for r, p in pin_set)
        nets.append(
            _Net(
                name,
                tuple(caps),
                pins_out,
                tuple(sorted(eligible_pins)),
                tuple(fixed_by_net.get(name, [])),
            )
        )

    for net in nets:
        for cap in net.caps:
            for j in cap.eligible:
                add_limits(cap, net.pins[j], net.name)
        for cap, pin in net.fixed:
            add_limits(cap, pin, net.name)

    row_nets: dict[int, set[int]] = {}
    for ni, net in enumerate(nets):
        for cap in net.caps:
            row_nets.setdefault(cap.row, set()).add(ni)
        for pin in net.pins:
            row_nets.setdefault(pin.row, set()).add(ni)
        for cap, pin in net.fixed:
            row_nets.setdefault(cap.row, set()).add(ni)
            row_nets.setdefault(pin.row, set()).add(ni)
    return _Model(
        float(ctx.param("epsilon", PARAMS)),
        mm_to_nm(float(ctx.param("reach_mm", PARAMS))),
        fps,
        static.stackup.board_thickness,
        forbidden,
        tuple(nets),
        {r: tuple(sorted(s)) for r, s in row_nets.items()},
        lims,
    )


# --------------------------------------------------------------------------- evaluation


def _distance(model: _Model, cap: _Cap, pin: _Pin, pose: px.PoseGetter) -> int:
    cp, qp = pose(cap.row), pose(pin.row)
    p = px.pad_centre(model.fps[cap.row], cap.pad, cp)
    q = px.pad_centre(model.fps[pin.row], pin.pad, qp)
    if cp[3] == qp[3]:
        return dist(p, q)
    if model.via_forbidden:
        g = dist(p, q)
        land = cap.radius + pin.radius
        if g < land:
            return px.hypot_round(land, model.thickness)
    return through_board(p, cp[3], q, qp[3], model.thickness)


def _lim(model: _Model, cap: _Cap, pin: _Pin, pose: px.PoseGetter) -> _Lim:
    lims = model.lims[(cap.row, cap.pad, pin.row, pin.pad)]
    if pose(cap.row)[3] != pose(pin.row)[3]:
        return lims.through
    if pin.hs:
        return lims.hs
    return lims.default


def _limit(model: _Model, cap: _Cap, pin: _Pin, pose: px.PoseGetter) -> int:
    return _lim(model, cap, pin, pose).nm


def _solve(
    model: _Model,
    net: _Net,
    pose: px.PoseGetter,
    prev: _Table | None = None,
    moved: frozenset[int] = frozenset(),
) -> tuple[_Result, _Table]:
    """Result of one supply net. With ``prev`` (the table of the state before the move) and the moved rows,
    distances between parts that did not move are taken from it, and an unchanged assignment input skips
    the assignment; the result is the same as a solve from scratch."""
    pairs: list[_Pair] = []
    for cap, pin in net.fixed:
        pairs.append(_Pair(cap, pin, _distance(model, cap, pin, pose), _limit(model, cap, pin, pose)))
    # integer cost of every eligible pair; a capacitor with no pin within reach is not a decoupling
    # capacitor of this board state: the lint skips it, the solver term keeps pulling it toward its
    # nearest pin so that moving a capacitor away is never a way to lower the objective
    old = prev.entries if prev is not None else None
    entries: dict[tuple[int, int], Entry] = {}
    k: list[dict[int, Entry]] = []
    best: list[int] = []
    active: list[_Cap] = []
    sig: list[tuple[int, tuple[tuple[int, Entry], ...]]] = []
    away: list[_Cap] = []
    away_excess = 0.0
    for ci, cap in enumerate(net.caps):
        row: dict[int, Entry] = {}
        cap_moved = cap.row in moved
        for j in cap.eligible:
            ent = None
            if old is not None and not cap_moved and net.pins[j].row not in moved:
                ent = old[(ci, j)]
            if ent is None:
                d = _distance(model, cap, net.pins[j], pose)
                lim = _limit(model, cap, net.pins[j], pose)
                ent = (px.assign_cost(d, lim), d, lim)
            row[j] = ent
            entries[(ci, j)] = ent
        near = {j: v for j, v in row.items() if v[1] <= model.reach}
        if not near:
            away.append(cap)
            first = min(row, key=lambda j: (row[j][0], j))
            away_excess += px.excess_cost(row[first][1], row[first][2])
            continue
        active.append(cap)
        k.append(near)
        sig.append((ci, tuple(sorted(near.items()))))
        first = min(near)
        for j in sorted(near):
            if near[j][0] < near[first][0]:
                first = j
        best.append(first)
    signature = tuple(sig)
    if prev is not None and prev.signature == signature:
        assigned = prev.assigned
    else:
        assigned = _assign(net, tuple(active), k, best)
    pairs.extend(assigned)
    cost = math.fsum(px.excess_cost(p.d, p.limit) for p in pairs)
    shaping = math.fsum(px.shaping_term(p.d, p.limit, model.epsilon) for p in pairs) + away_excess
    return _Result(tuple(pairs), cost, shaping, tuple(away)), _Table(entries, signature, assigned)


def _assign(
    net: _Net, caps: tuple[_Cap, ...], k: Sequence[Mapping[int, Entry]], best: Sequence[int]
) -> tuple[_Pair, ...]:
    """Minimum-cost assignment of the capacitors in reach to the pins (the rest of ``_solve``)."""
    n = len(caps)
    if not n:
        return ()
    reach = net.reachable
    col_of = {pin_index: c for c, pin_index in enumerate(reach)}
    n_cols = max(len(reach), n)
    big = sum(max(c for c, _, _ in r.values()) for r in k) + 1
    matrix: list[list[int]] = []
    for i in range(n):
        line = [big] * n_cols
        for j, (c, _, _) in k[i].items():
            line[col_of[j]] = c
        spare = k[i][best[i]][0]
        for c in range(len(reach), n_cols):
            line[c] = spare
        matrix.append(line)
    out: list[_Pair] = []
    for i, col in enumerate(px.hungarian(matrix)):
        pin_index = reach[col] if col < len(reach) else best[i]
        if pin_index not in k[i]:  # forced onto an unreachable pin: score it as a spare instead
            pin_index = best[i]
        _, d, lim = k[i][pin_index]
        out.append(_Pair(caps[i], net.pins[pin_index], d, lim))
    return tuple(out)


def _evaluate(model: _Model, poses: px.Poses) -> tuple[tuple[_Result, ...], tuple[_Table, ...]]:
    solved = [_solve(model, net, poses.at) for net in model.nets]
    return tuple(r for r, _ in solved), tuple(t for _, t in solved)


# --------------------------------------------------------------------------- who serves whom


def serving(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> list[dict[str, Any]]:
    """The decoupling capacitors of the board and the supply pin each one serves in the assignment the rule
    scores (read only, for the agent facts).

    One row per capacitor: ``cap`` / ``cap_id``, ``net``, ``ic`` / ``pin`` (``"U1.14"``), ``distance_mm``,
    ``limit_mm`` and ``status``: ``ok``, ``far`` (over its limit, the rule fires), ``out_of_reach`` (no
    supply pin within reach, so the rule does not judge it; ``ic`` / ``pin`` then name the nearest eligible
    pin) or ``fixed`` (assigned by an approved intent entry). A row that is not ``ok`` also lists
    ``net_ics``: every IC with a supply pin on the capacitor's net, nearest first, so a capacitor that
    sits far from its IC still shows the candidates. Sorted by capacitor reference."""
    model = _build(static, intent, ctx)
    poses = px.Poses.of(placement)
    rows: list[dict[str, Any]] = []

    def row(net: str, cap: _Cap, pin: _Pin, d: int, lim: int, status: str) -> dict[str, Any]:
        cfp, ifp = model.fps[cap.row], model.fps[pin.row]
        return {
            "cap": cfp.ref,
            "cap_id": cfp.key,
            "net": net,
            "ic": ifp.ref,
            "ic_id": ifp.key,
            "pin": px.pin_token(ifp, pin.pad),
            "distance_mm": nm_to_mm(d),
            "limit_mm": nm_to_mm(lim),
            "status": status,
        }

    def candidates(net: Any, cap: _Cap) -> list[str]:
        best: dict[int, int] = {}
        for pin in net.pins:
            d = _distance(model, cap, pin, poses.at)
            if pin.row not in best or d < best[pin.row]:
                best[pin.row] = d
        return [model.fps[r].ref for r in sorted(best, key=lambda r: (best[r], r))][:4]

    for net, result in zip(model.nets, _evaluate(model, poses)[0], strict=True):
        fixed = {id(c) for c, _p in net.fixed}
        for pair in result.pairs:
            status = "fixed" if id(pair.cap) in fixed else ("ok" if pair.d <= pair.limit else "far")
            rows.append(row(net.name, pair.cap, pair.pin, pair.d, pair.limit, status))
            if status == "far":
                rows[-1]["net_ics"] = candidates(net, pair.cap)
        for cap in result.out_of_reach:
            best = min(
                cap.eligible,
                key=lambda j, cap=cap: (_distance(model, cap, net.pins[j], poses.at), j),
            )
            pin = net.pins[best]
            rows.append(
                row(
                    net.name,
                    cap,
                    pin,
                    _distance(model, cap, pin, poses.at),
                    _limit(model, cap, pin, poses.at),
                    "out_of_reach",
                )
            )
            rows[-1]["net_ics"] = candidates(net, cap)
    rows.sort(key=lambda r: (_natural_key(r["cap"]), r["cap_id"]))
    return rows


def _natural_key(ref: str) -> tuple[Any, ...]:
    import re

    return tuple((0, int(s), "") if s.isdigit() else (1, 0, s) for s in re.split(r"(\d+)", ref) if s)


# --------------------------------------------------------------------------- rule


class ProxDecap:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P1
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
        model = _build(static, intent, ctx)
        poses = px.Poses.of(placement)
        out: list[Violation] = []
        for net, result in zip(model.nets, _evaluate(model, poses)[0], strict=True):
            for cap in result.out_of_reach:
                cap_fp = model.fps[cap.row]
                ctx.unknown(
                    "decap_out_of_reach",
                    f"{RULE_ID}: {cap_fp.ref} on {net.name} has no supply pin within "
                    f"{px.fmt_mm(model.reach)} mm; not treated as a decoupling capacitor",
                    refs=(cap_fp.ref,),
                    ids=(cap_fp.key,),
                )
            for pair in result.pairs:
                if pair.d <= pair.limit:
                    continue
                cap_fp, ic_fp = model.fps[pair.cap.row], model.fps[pair.pin.row]
                pose = poses.at(pair.cap.row)
                out.append(
                    Violation(
                        RULE_ID,
                        (cap_fp.key, ic_fp.key),
                        (cap_fp.ref, ic_fp.ref),
                        net.name,
                        pair.d,
                        pair.limit,
                        "mm",
                        px.pad_centre(cap_fp, pair.cap.pad, pose),
                        cost=px.excess_cost(pair.d, pair.limit),
                        side=px.pair_side(pose[3], poses.side[pair.pin.row]),
                        nets=(net.name,),
                        pins=(px.pin_token(cap_fp, pair.cap.pad), px.pin_token(ic_fp, pair.pin.pad)),
                        limit_ref=_lim(model, pair.cap, pair.pin, poses.at).limit,
                    )
                )
        return out

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        model = _build(static, intent, ctx)
        poses = px.Poses.of(placement)
        results, tables = _evaluate(model, poses)
        return _State(model, poses, results, ctx.weight, tables)

    def _affected(self, state: _State, move: Move) -> tuple[int, ...]:
        found: set[int] = set()
        for r in move.rows:
            found.update(state.model.row_nets.get(r, ()))
        return tuple(sorted(found))

    def _after(self, state: _State, move: Move, nets: Sequence[int]) -> dict[int, tuple[_Result, _Table]]:
        key = (move.rows, move.x, move.y, move.rot, move.side)
        if state.memo and state.memo[0][0] == key:
            return state.memo[0][1]
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        pose = px.overlay(state.poses, new)
        moved = frozenset(move.rows)
        out = {i: _solve(state.model, state.model.nets[i], pose, state.tables[i], moved) for i in nets}
        state.memo[:] = [(key, out)]
        return out

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the weighted lint cost. Only the supply nets the moved parts belong to are re-solved,
        reusing the distances of parts that did not move and the assignment when its input is unchanged."""
        assert isinstance(state, _State)
        nets = self._affected(state, move)
        after = self._after(state, move, nets)
        diff = math.fsum(after[i][0].cost - state.results[i].cost for i in nets)
        return Delta(0, 0, state.weight * diff)

    def shaping(self, state: RuleState, move: Move) -> float:
        """Change of the weighted below-limit gradient, for the solver objective only (never reported)."""
        assert isinstance(state, _State)
        nets = self._affected(state, move)
        after = self._after(state, move, nets)
        return state.weight * math.fsum(after[i][0].shaping - state.results[i].shaping for i in nets)

    def shaping_total(self, state: RuleState) -> float:
        """Weighted below-limit gradient of the whole state (solver objective only)."""
        assert isinstance(state, _State)
        return state.weight * math.fsum(r.shaping for r in state.results)

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the (capacitor, supply pin) pairs the assignment scores."""
        model = _build(static, intent, ctx)
        return sum(len(n.fixed) + len(n.caps) for n in model.nets), len(violations)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        nets = self._affected(state, move)
        after = self._after(state, move, nets)
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        results = tuple(after[i][0] if i in after else res for i, res in enumerate(state.results))
        tables = tuple(after[i][1] if i in after else t for i, t in enumerate(state.tables))
        return _State(state.model, state.poses.moved(new), results, state.weight, tables)

    def hint(self, v: Violation) -> str:
        cap, ic = v.refs
        pin = px.split_pin(px.violation_pin(v, 1))[1]
        through = "; through board" if v.side == "both" else ""
        limit = px.fmt_mm(v.limit or 0)
        return f"Move {cap} next to {ic} pin {pin}: {px.fmt_mm(v.measured)} mm, limit {limit} mm{through}."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        cap, ic = v.refs
        pin = px.split_pin(px.violation_pin(v, 1))[1]
        actions = [px.place_adjacent(cap, ic, pin)]
        if v.side == "both":
            actions.append(FixAction("flip", {"ref": cap}))
        return actions


REGISTRY.register(ProxDecap())
