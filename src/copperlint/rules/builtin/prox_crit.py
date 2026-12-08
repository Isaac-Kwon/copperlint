"""PROX-CRIT: critical parts close to the pins they depend on.

Three kinds of terms, each one (part pad, target pad) distance with its own limit:
crystal to the clock pins it drives, load capacitor to the crystal, and pairs the design intent names.
Only terms above their limit are reported. The below-limit gradient is exposed as ``shaping`` for the
solver and never appears in the report.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.geometry import through_board
from copperlint.core.model import BoardStatic, Footprint, Placement, Point, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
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
from copperlint.rules.builtin._intent import approved
from copperlint.rules.params import group_key, pair_key, part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PROX-CRIT"

_KEYS: frozenset[KeyKind] = frozenset({"pair", "pin", "part"})

PARAMS: Mapping[str, Param] = {
    "epsilon": Param(
        px.EPSILON,
        "ratio",
        "slope of the below-limit gradient, solver shaping only; provisional default",
        minimum=0.0,
    ),
    "load_cap_max_distance_mm": Param(
        5.0,
        "mm",
        "85th percentile of load capacitor to crystal pad distances on public boards, 4.99 mm, n = 28; "
        "through-hole crystals have a pad pitch of 4.9 mm, so the capacitors sit beside the pads at "
        "4.6 to 5.0 mm",
        minimum=0.001,
        keys=frozenset({"pair", "part"}),
        stricter="lower",
    ),
    "max_distance_mm": Param(
        7.5,
        "mm",
        "95th percentile of crystal pad to clock pin distances on 8 public boards, 7.34 mm, n = 24, "
        "rounded up (the 85th percentile, 5.92 mm, fired on a 32 kHz RTC crystal at 6.8 mm); "
        "the cited ceiling is 12 mm, no more than 0.5 inch between the circuit components and the pins "
        "(Microchip PIC16(L)F18425/45 data sheet, section 2.5, External Oscillator Pins)",
        minimum=0.001,
        keys=_KEYS,
        stricter="lower",
    ),
    "filter_max_distance_mm": Param(
        5.0,
        "mm",
        "(heuristic) largest pad distance of an analog filter part to the pin it serves; qualitative sources "
        "only: the fly-wheel RC filters are placed immediately next to the input pins (TI ADS8353-Q1 data "
        "sheet, section 8.4.1, Layout Guidelines), place the low pass filter as close as possible to the "
        "analog input signals (Intel MAX 10 ADC user guide, board design for analog input); no document "
        "states a number, so a part's own data sheet value belongs in the filter entry's max_distance_mm",
        minimum=0.001,
        keys=frozenset({"group", "pair", "part", "pin"}),
        stricter="lower",
    ),
    "opposite_side_penalty_mm": Param(
        2.0,
        "mm",
        "provisional default added to a load capacitor distance when it sits on the other side of the board; "
        "load capacitors belong next to the oscillator on the same side "
        "(Microchip PIC16(L)F18425/45 data sheet, section 2.5)",
    ),
}

CRYSTAL = "xtal"
LOAD = "load"
INTENT = "intent"
FILTER = "filter"


@dataclass(frozen=True, slots=True)
class _Term:
    kind: str
    disc: str
    part: int
    target: int
    pairs: tuple[tuple[int | None, int | None], ...]
    """Candidate (part pad, target pad) pairs; ``(None, None)`` means footprint origins."""
    lim: Limit
    penalty: int

    @property
    def limit(self) -> int:
        return mm_to_nm(float(self.lim.value))


@dataclass(frozen=True, slots=True)
class _Value:
    d: int
    pair: int
    cost: float
    shaping: float


@dataclass(frozen=True)
class _Model:
    epsilon: float
    fps: tuple[Footprint, ...]
    thickness: int
    terms: tuple[_Term, ...]
    row_terms: Mapping[int, tuple[int, ...]]


@dataclass(frozen=True)
class _State(RuleState):
    model: _Model
    poses: px.Poses
    values: tuple[_Value, ...]
    weight: float


# --------------------------------------------------------------------------- model


def _build(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> _Model:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    fps = static.footprints
    facts = ctx.facts
    resolver = px.Resolver(static, intent)
    kinds = px.facts_nets(facts)
    roles = {str(c["id"]): str(c.get("role", "")) for c in px.as_list(facts.get("components"))}
    penalty = mm_to_nm(float(ctx.param("opposite_side_penalty_mm", PARAMS)))

    net_pads: dict[str, list[tuple[int, int]]] = {}
    for row, fp in enumerate(fps):
        for pi, pad in enumerate(fp.pads):
            if pad.net is not None:
                net_pads.setdefault(pad.net, []).append((row, pi))

    terms: list[_Term] = []

    for cr in px.as_list(facts.get("crystals")):
        x_row = resolver.row_of_id(str(cr["component"]["id"]))
        if x_row is None:
            ctx.unknown("other", f"crystal {cr['component']['ref']} not on the board")
            continue
        x_fp = fps[x_row]
        x_nets = sorted(
            {
                p.net
                for p in x_fp.pads
                if p.net is not None and kinds.get(p.net) != "ground" and len(net_pads[p.net]) >= 2
            }
        )
        if not x_nets:
            ctx.unknown("other", f"crystal {x_fp.ref} has no signal nets", (x_fp.ref,))
            continue

        for pin in px.as_list(cr.get("clock_pins")):
            ic_row = resolver.row_of_id(str(pin["id"]))
            ic_pad = px.pad_by_number(fps[ic_row], str(pin["pad"])) if ic_row is not None else None
            net = fps[ic_row].pads[ic_pad].net if ic_row is not None and ic_pad is not None else None
            if ic_row is None or ic_pad is None or net is None:
                ctx.unknown("other", f"clock pin {pin.get('ref')}.{pin.get('pad')} not usable", (x_fp.ref,))
                continue
            cand = px.pads_on_net(x_fp, net)
            if not cand:  # one hop through a series resistor
                cand = _through_resistor(fps, net_pads, roles, x_row, x_nets, net)
            if not cand:
                ctx.unknown("other", f"no crystal pad reaches {pin.get('ref')}.{pin.get('pad')}", (x_fp.ref,))
                continue
            ic_pin = pin_key(fps[ic_row], ic_pad)
            lim = ctx.limit_for(
                "max_distance_mm",
                PARAMS,
                (pair_key(part_key(x_fp), ic_pin), ic_pin, part_key(x_fp)),
            )
            terms.append(
                _Term(
                    CRYSTAL,
                    f"{CRYSTAL}/{fps[ic_row].key}#{fps[ic_row].pads[ic_pad].number}",
                    x_row,
                    ic_row,
                    tuple((c, ic_pad) for c in cand),
                    lim,
                    0,
                )
            )

        for lc in px.as_list(cr.get("load_caps")):
            c_row = resolver.row_of_id(str(lc["id"]))
            if c_row is None:
                ctx.unknown("other", f"load capacitor {lc.get('ref')} not on the board", (x_fp.ref,))
                continue
            chosen = next((n for n in x_nets if px.pads_on_net(fps[c_row], n)), None)
            if chosen is None:
                ctx.unknown("other", f"load capacitor {fps[c_row].ref} not on a crystal net", (x_fp.ref,))
                continue
            c_pad = px.pads_on_net(fps[c_row], chosen)[0]
            lim = ctx.limit_for(
                "load_cap_max_distance_mm",
                PARAMS,
                (pair_key(part_key(fps[c_row]), part_key(x_fp)), part_key(fps[c_row]), part_key(x_fp)),
            )
            terms.append(
                _Term(
                    LOAD,
                    f"{LOAD}/{chosen}",
                    c_row,
                    x_row,
                    tuple((c_pad, xp) for xp in px.pads_on_net(x_fp, chosen)),
                    lim,
                    penalty,
                )
            )

    for entry in px.approved_entries(intent, RULE_ID):
        eid = str(entry.get("id", ""))
        part = resolver.row_of_token(str(entry.get("component", "")))
        target = entry.get("target")
        t_row = (
            resolver.row_of_token(str(target.get("ref", ""))) if isinstance(target, Mapping) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        )
        if part is None or t_row is None or not isinstance(target, Mapping):
            ctx.unknown("other", f"intent entry {eid}: component or target not found")
            continue
        pairs: tuple[tuple[int | None, int | None], ...]
        token = target.get("pin")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        t_key = part_key(fps[t_row])
        if token is not None:
            t_pad = px.pad_by_token(fps[t_row], str(token))  # pyright: ignore[reportUnknownArgumentType]
            if t_pad is None:
                ctx.unknown("other", f"intent entry {eid}: target pin {token} not found")
                continue
            t_key = pin_key(fps[t_row], t_pad)
            net = fps[t_row].pads[t_pad].net
            own = px.pads_on_net(fps[part], net) if net is not None else ()
            own = own or tuple(range(len(fps[part].pads)))
            pairs = tuple((p, t_pad) for p in own)
        else:
            shared = [
                (p, q)
                for p, pa in enumerate(fps[part].pads)
                if pa.net is not None and kinds.get(pa.net) != "ground"
                for q, pb in enumerate(fps[t_row].pads)
                if pb.net == pa.net
            ]
            pairs = tuple(shared)
        # a pair the intent names without a limit follows the crystal limit
        limit = ctx.limit_for("max_distance_mm", PARAMS, (pair_key(part_key(fps[part]), t_key),))
        terms.append(_Term(INTENT, f"{INTENT}/{eid}", part, t_row, pairs or ((None, None),), limit, 0))

    for entry in approved(intent, "filters"):
        if entry.get("kind") == "psu_filter":
            continue  # judged by PSU-AN-FILTER
        terms.extend(_filter_terms(static, intent, ctx, resolver, entry, penalty))

    row_terms: dict[int, set[int]] = {}
    for i, t in enumerate(terms):
        row_terms.setdefault(t.part, set()).add(i)
        row_terms.setdefault(t.target, set()).add(i)
    return _Model(
        float(ctx.param("epsilon", PARAMS)),
        fps,
        static.stackup.board_thickness,
        tuple(terms),
        {r: tuple(sorted(s)) for r, s in row_terms.items()},
    )


def _filter_terms(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    resolver: px.Resolver,
    entry: Mapping[str, Any],
    penalty: int,
) -> list[_Term]:
    """One term per part of an approved ``filters`` entry: its pad on the target net (else any pad) to the
    target pin. A driver entry has no default distance: without a limit of its own it is listed as unknown."""
    fps = static.footprints
    eid = str(entry.get("id", ""))
    ref, number = px.split_pin(str(entry.get("target", "")))
    t_row = resolver.row_of_token(ref)
    t_pad = px.pad_by_number(fps[t_row], number) if t_row is not None else None
    if t_row is None or t_pad is None:
        ctx.unknown("other", f"filter entry {eid}: target pin {entry.get('target')} not found")
        return []
    net = fps[t_row].pads[t_pad].net
    out: list[_Term] = []
    for token in px.as_list(entry.get("components")):
        row = resolver.row_of_token(str(token))
        if row is None:
            ctx.unknown("other", f"filter entry {eid}: component {token} not found")
            continue
        if row == t_row:
            ctx.unknown("other", f"filter entry {eid}: component {token} is the target part")
            continue
        own = px.pads_on_net(fps[row], net) if net is not None else ()
        own = own or tuple(range(len(fps[row].pads)))
        lim = ctx.limit_for(
            "filter_max_distance_mm",
            PARAMS,
            (group_key(f"filters/{eid}"), pair_key(part_key(fps[row]), pin_key(fps[t_row], t_pad))),
        )
        if entry.get("kind") == "adc_driver" and lim.layer != "instance":
            ctx.unknown(
                "filters:limit_required",
                f"filter entry {eid}: a driver has no default distance; set max_distance_mm",
            )
            continue
        out.append(
            _Term(
                FILTER,
                f"{FILTER}/{eid}/{fps[row].key}",
                row,
                t_row,
                tuple((p, t_pad) for p in own),
                lim,
                penalty,
            )
        )
    return out


def _through_resistor(
    fps: tuple[Footprint, ...],
    net_pads: Mapping[str, Sequence[tuple[int, int]]],
    roles: Mapping[str, str],
    x_row: int,
    x_nets: Sequence[str],
    net: str,
) -> tuple[int, ...]:
    """Crystal pads on the crystal-side net of a two-pad part that links the crystal to ``net``."""
    for x in x_nets:
        for r, _pi in net_pads.get(x, ()):
            fp = fps[r]
            if r == x_row or roles.get(fp.key, "passive") != "passive":
                continue
            netted = [p.net for p in fp.pads if p.net is not None]
            if len(netted) == 2 and x != net and set(netted) == {x, net}:
                return px.pads_on_net(fps[x_row], x)
    return ()


# --------------------------------------------------------------------------- evaluation


def _point(fp: Footprint, pad: int | None, pose: px.Pose) -> Point:
    return (pose[0], pose[1]) if pad is None else px.pad_centre(fp, pad, pose)


def _value(model: _Model, term: _Term, pose: px.PoseGetter) -> _Value:
    pp, tp = pose(term.part), pose(term.target)
    best_d = -1
    best_i = 0
    for i, (a, b) in enumerate(term.pairs):
        d = through_board(
            _point(model.fps[term.part], a, pp),
            pp[3],
            _point(model.fps[term.target], b, tp),
            tp[3],
            model.thickness,
        )
        if pp[3] != tp[3]:
            d += term.penalty
        if best_d < 0 or d < best_d:
            best_d, best_i = d, i
    return _Value(
        best_d, best_i, px.excess_cost(best_d, term.limit), px.shaping_term(best_d, term.limit, model.epsilon)
    )


def _evaluate(model: _Model, pose: px.PoseGetter) -> tuple[_Value, ...]:
    return tuple(_value(model, t, pose) for t in model.terms)


# --------------------------------------------------------------------------- rule


class ProxCrit:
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
        for term, val in zip(model.terms, _evaluate(model, poses.at), strict=True):
            if val.d <= term.limit:
                continue
            part_fp, target_fp = model.fps[term.part], model.fps[term.target]
            a, b = term.pairs[val.pair]
            pins: tuple[str, ...] = ()
            nets: tuple[str, ...] = ()
            if a is not None and b is not None:
                pins = (px.pin_token(part_fp, a), px.pin_token(target_fp, b))
                net = part_fp.pads[a].net
                if net is not None and net == target_fp.pads[b].net:
                    nets = (net,)
                elif term.kind == CRYSTAL and target_fp.pads[b].net is not None:
                    nets = (str(target_fp.pads[b].net),)
            out.append(
                Violation(
                    RULE_ID,
                    (part_fp.key, target_fp.key),
                    (part_fp.ref, target_fp.ref),
                    term.disc,
                    val.d,
                    term.limit,
                    "mm",
                    _point(part_fp, a, poses.at(term.part)),
                    cost=val.cost,
                    side=px.pair_side(poses.side[term.part], poses.side[term.target]),
                    nets=nets,
                    pins=pins,
                    limit_ref=term.lim,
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
        return _State(model, poses, _evaluate(model, poses.at), ctx.weight)

    def _after(self, state: _State, move: Move) -> dict[int, _Value]:
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        pose = px.overlay(state.poses, new)
        found: set[int] = set()
        for r in move.rows:
            found.update(state.model.row_terms.get(r, ()))
        return {i: _value(state.model, state.model.terms[i], pose) for i in sorted(found)}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the weighted lint cost; only the terms that involve a moved part are recomputed."""
        assert isinstance(state, _State)
        after = self._after(state, move)
        return Delta(0, 0, state.weight * math.fsum(v.cost - state.values[i].cost for i, v in after.items()))

    def shaping(self, state: RuleState, move: Move) -> float:
        """Change of the weighted below-limit gradient, for the solver objective only (never reported)."""
        assert isinstance(state, _State)
        after = self._after(state, move)
        return state.weight * math.fsum(v.shaping - state.values[i].shaping for i, v in after.items())

    def shaping_total(self, state: RuleState) -> float:
        """Weighted below-limit gradient of the whole state (solver objective only)."""
        assert isinstance(state, _State)
        return state.weight * math.fsum(v.shaping for v in state.values)

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the terms: crystal to clock pin, load capacitor to crystal, intent pairs."""
        return len(_build(static, intent, ctx).terms), len(violations)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        after = self._after(state, move)
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        values = tuple(after.get(i, v) for i, v in enumerate(state.values))
        return _State(state.model, state.poses.moved(new), values, state.weight)

    def hint(self, v: Violation) -> str:
        part, target = v.refs
        d, limit = px.fmt_mm(v.measured), px.fmt_mm(v.limit or 0)
        pad = px.split_pin(px.violation_pin(v, 1))[1]
        if v.discriminator.startswith(CRYSTAL + "/"):
            return f"Move {part} next to {target} (pin {pad}): {d} mm, limit {limit} mm."
        if v.discriminator.startswith(LOAD + "/"):
            same = "" if v.side == "both" else " on the same side"
            return f"Put load cap {part} beside {target}{same}: {d} mm, limit {limit} mm."
        if v.discriminator.startswith(FILTER + "/"):
            entry = v.discriminator.split("/")[1]
            where = f"{target}.{pad}" if pad else target
            return f"Filter part {part} should be within {limit} mm of {where} (filter {entry}): {d} mm."
        entry = v.discriminator.partition("/")[2]
        where = f"{target}.{pad}" if pad else target
        return f"{part} should be within {limit} mm of {where} (intent {entry}): {d} mm."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        part, target = v.refs
        pad = px.split_pin(px.violation_pin(v, 1))[1]
        actions = [px.place_adjacent(part, target, pad)]
        if v.discriminator.startswith(LOAD + "/") and v.side == "both":
            actions.append(FixAction("flip", {"ref": part}))
        return actions


REGISTRY.register(ProxCrit())
