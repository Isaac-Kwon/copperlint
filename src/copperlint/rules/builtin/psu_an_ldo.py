# ruff: noqa: E501
"""PSU-AN-LDO: a linear regulator that feeds an analog load sits with its capacitors at its pins, its ground
on the analog ground, and nearer to its load than to the noisy supply.

For every approved ``ldos`` entry (``ic``, ``input_pin``, ``output_pin``) the rule reports:

* ``in_cap`` / ``out_cap``: no capacitor from the input (output) net to a ground net exists (netlist);
* ``in_far`` / ``out_far``: the nearest such capacitor is more than ``max_cap_dist_mm`` from the pin (pad
  centre distance, through the board for parts on opposite sides);
* ``ground``: with ``ground_nets`` declared, a ground pin of the regulator (``ground_pin``, else every pad
  whose pin function reads as a ground) is on another net: the return runs to the wrong ground (netlist);
* ``sense``: with ``sense: remote`` and a ``feedback_pin``, the feedback net reaches no load pin, directly or
  through a resistor (the divider): the regulator regulates at its own pin and not at the load (netlist);
* ``flow``: with a ``source`` pin and ``loads`` declared, the regulator's output pin is farther from its
  nearest load than its input pin is from the source: the regulator hangs on the noisy supply instead of at
  the load, so the long run carries the clean rail (placement).

Sources: capacitors at the input and output pins and the short feedback and ground returns are the common
data-sheet layout guidance for linear regulators (for example TI SLVA072 and the layout sections of TI LDO
data sheets; the exact wording and numbers were not fetched). No source gives a distance: 5 mm for the
capacitors is a heuristic, a required-input style default that the entry's ``max_cap_dist_mm`` overrides. The
``flow`` comparison has no number. ``delta_cost`` is exact for the two distance checks.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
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
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _netlist as nl
from copperlint.rules.builtin import _pose_terms as pt
from copperlint.rules.builtin import _psu as ps
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, as_map, excess_cost, facts_nets, fmt_mm, pad_centre
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.params import group_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "PSU-AN-LDO"
SECTION = "ldos"
_KEYS: frozenset[KeyKind] = frozenset({"pin", "group"})
PARAMS: Mapping[str, Param] = {
    "max_cap_dist_mm": Param(
        5.0,
        "mm",
        "(heuristic) largest pad distance of the nearest input / output capacitor from the regulator pin; "
        "regulator data sheets say 'close to the pin' and give no number (TI SLVA072 wording not fetched)",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class _Ldo:
    id: str
    row: int
    in_pad: PadRef
    out_pad: PadRef
    in_caps: tuple[tuple[int, int], ...]
    out_caps: tuple[tuple[int, int], ...]
    ground_nets: tuple[str, ...]
    ground_pads: tuple[PadRef, ...]
    loads: tuple[PadRef, ...]
    source: PadRef | None
    feedback: PadRef | None
    remote: bool


def _net(static: BoardStatic, ref: PadRef) -> str | None:
    return static.footprints[ref.fp].pads[ref.pad].net


def _read(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[_Ldo]:
    roles = mx.roles_of(ctx.facts)
    kinds = facts_nets(ctx.facts)
    out: list[_Ldo] = []
    for n, e in enumerate(approved(intent, SECTION)):
        eid = str(e.get("id", f"ldo{n}"))
        row = resolve_token(static, intent, str(e.get("ic", "")))
        if row is None:
            ctx.unknown(f"{RULE_ID}:token", f"{SECTION}/{eid}: ic {e.get('ic')!r} names no single part")
            continue
        pads: dict[str, PadRef | None] = {}
        for key in ("input_pin", "output_pin", "ground_pin", "source", "feedback_pin"):
            if e.get(key) is None:
                pads[key] = None
                continue
            ref = ps.pin_pad(static, intent, str(e[key]))
            if ref is None:
                ctx.unknown(f"{RULE_ID}:pin_missing", f"{SECTION}/{eid}: pin {e[key]!r} names no pad")
            pads[key] = ref
        in_pad, out_pad = pads["input_pin"], pads["output_pin"]
        if in_pad is None or out_pad is None or _net(static, in_pad) is None or _net(static, out_pad) is None:
            ctx.unknown(
                f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: input_pin and output_pin must sit on nets"
            )
            continue
        if not kinds:
            ctx.unknown(
                f"{RULE_ID}:facts", f"{SECTION}/{eid}: no net kinds in the facts; capacitors not judged"
            )
        in_net, out_net = str(_net(static, in_pad)), str(_net(static, out_pad))
        ground_pads: list[PadRef] = []
        if pads["ground_pin"] is not None:
            ground_pads = [pads["ground_pin"]]
        elif e.get("ground_nets"):
            ground_pads = [
                PadRef(row, i)
                for i, p in enumerate(static.footprints[row].pads)
                if p.net is not None and p.pinfunction and mx.GROUND_FUNCTION.match(p.pinfunction)
            ]
            if not ground_pads:
                ctx.unknown(
                    f"{RULE_ID}:ground_pins", f"{SECTION}/{eid}: no ground pin found on the regulator"
                )
        loads: list[PadRef] = []
        for tok in as_list(e.get("loads")):
            ref = ps.pin_pad(static, intent, str(tok))
            if ref is None:
                ctx.unknown(f"{RULE_ID}:pin_missing", f"{SECTION}/{eid}: load pin {tok!r} names no pad")
            else:
                loads.append(ref)
        out.append(
            _Ldo(
                eid,
                row,
                in_pad,
                out_pad,
                tuple(ps.caps_to_ground(static, roles, kinds, in_net)) if kinds else (),
                tuple(ps.caps_to_ground(static, roles, kinds, out_net)) if kinds else (),
                tuple(str(x) for x in as_list(e.get("ground_nets"))),
                tuple(ground_pads),
                tuple(loads),
                pads["source"],
                pads["feedback_pin"],
                e.get("sense") == "remote",
            )
        )
    return out


def _cap_options(ldo: _Ldo, side: str) -> list[tuple[int, PadRef]]:
    caps = ldo.in_caps if side == "in" else ldo.out_caps
    return [(r, PadRef(r, i)) for r, i in caps if r != ldo.row]


def _cap_term(static: BoardStatic, lim: Limit, ldo: _Ldo, side: str) -> pt.GTerm | None:
    pin = ldo.in_pad if side == "in" else ldo.out_pad
    options = _cap_options(ldo, side)
    if not options:
        return None
    limit = mm_to_nm(float(lim.value))
    rows = (ldo.row, *sorted({r for r, _ in options}))

    def measure(pose: pt.PoseOf) -> tuple[int, float]:
        d = min(ps.pad_dist(static, pose, ref, pin) for _, ref in options)
        return d, excess_cost(d, limit)

    return pt.GTerm(f"{ldo.id}|{side}_far", rows, measure)


def _flow_dists(static: BoardStatic, ldo: _Ldo, pose: pt.PoseOf) -> tuple[int, int]:
    assert ldo.source is not None
    d_src = ps.pad_dist(static, pose, ldo.in_pad, ldo.source)
    d_load = min(ps.pad_dist(static, pose, ldo.out_pad, ld) for ld in ldo.loads)
    return d_load, d_src


def _flow_term(static: BoardStatic, ldo: _Ldo) -> pt.GTerm | None:
    if ldo.source is None or not ldo.loads:
        return None
    rows = tuple(sorted({ldo.row, ldo.source.fp, *(ld.fp for ld in ldo.loads)}))

    def measure(pose: pt.PoseOf) -> tuple[int, float]:
        d_load, d_src = _flow_dists(static, ldo, pose)
        return d_load, (d_load - d_src) / d_load if d_load > d_src else 0.0

    return pt.GTerm(f"{ldo.id}|flow", rows, measure)


def _terms(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[pt.GTerm], dict[str, Limit]]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    terms: list[pt.GTerm] = []
    limits: dict[str, Limit] = {}
    for ldo in _read(static, intent, ctx):
        fp = static.footprints[ldo.row]
        for side, pin in (("in", ldo.in_pad), ("out", ldo.out_pad)):
            lim = ctx.limit_for(
                "max_cap_dist_mm", PARAMS, [pin_key(fp, pin.pad), group_key(f"{SECTION}/{ldo.id}")]
            )
            t = _cap_term(static, lim, ldo, side)
            if t is not None:
                terms.append(t)
                limits[t.key] = lim
        f = _flow_term(static, ldo)
        if f is not None:
            terms.append(f)
    return terms, limits


def _static_findings(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    pose = poses(placement)
    found: list[Violation] = []
    checked = 0
    ldos = _read(static, intent, ctx)
    for ldo in ldos:
        fp = static.footprints[ldo.row]
        at = pad_centre(fp, ldo.out_pad.pad, pose[ldo.row])

        def add(
            check: str,
            net: str,
            detail: str,
            ldo: _Ldo = ldo,
            at: tuple[int, int] = at,
            extra: dict[str, Any] | None = None,
        ) -> None:
            f = static.footprints[ldo.row]
            found.append(
                Violation(
                    RULE_ID,
                    (f.key,),
                    (f.ref,),
                    f"{ldo.id}|{check}|{net}",
                    1,
                    0,
                    "count",
                    at,
                    cost=1.0,
                    nets=(net,),
                    extra={"entry": ldo.id, "check": check, "detail": detail, **(extra or {})},
                )
            )

        kinds = facts_nets(ctx.facts)
        for side, pin, caps in (("in", ldo.in_pad, ldo.in_caps), ("out", ldo.out_pad, ldo.out_caps)):
            if not kinds:
                continue
            checked += 1
            net = str(_net(static, pin))
            if not caps:
                add(f"{side}_cap", net, f"no capacitor from {net} to a ground net")
        if ldo.ground_nets and ldo.ground_pads:
            for g in ldo.ground_pads:
                checked += 1
                net = _net(static, g)
                if net not in ldo.ground_nets:
                    add(
                        "ground",
                        str(net),
                        f"ground pin {fp.ref}.{fp.pads[g.pad].number} is on {net}, not on {', '.join(ldo.ground_nets)}",
                    )
        if ldo.remote and ldo.feedback is not None and ldo.loads:
            checked += 1
            fb = _net(static, ldo.feedback)
            load_nets = {n for ld in ldo.loads if (n := _net(static, ld)) is not None}
            ok = fb in load_nets or any(nl.joined_by_resistor(static, fb, ln) for ln in load_nets)
            if not ok:
                add("sense", str(fb), f"feedback net {fb} reaches no load pin: no remote sense")
    terms, _ = _terms(static, intent, ctx)
    return found, checked + len(terms), len(ldos)


class PsuAnLdo:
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
        found, _, entries = _static_findings(static, placement, intent, ctx)
        if entries == 0:
            ctx.not_applicable("no approved ldos entry whose input and output pins sit on nets")
            return found
        ctx = with_overrides(ctx, static, intent, PARAMS)
        terms, limits = _terms(static, intent, ctx)
        state = pt.make_state(static, placement, terms, ctx.weight)
        ldos = {ldo.id: ldo for ldo in _read(static, intent, ctx)}
        po = pt.PoseOf(state.pose)
        for term, (measured, cost) in zip(state.terms, state.vals, strict=True):
            if cost <= 0.0:
                continue
            eid, check = term.key.split("|")[:2]
            ldo = ldos[eid]
            fp = static.footprints[ldo.row]
            if check == "flow":
                d_load, d_src = _flow_dists(static, ldo, po)
                found.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        term.key,
                        d_load,
                        d_src,
                        "mm",
                        pad_centre(fp, ldo.out_pad.pad, state.pose[ldo.row]),
                        cost=cost,
                        extra={
                            "entry": eid,
                            "check": "flow",
                            "detail": "farther from the load than from the source",
                        },
                    )
                )
                continue
            side = check.split("_")[0]
            pin = ldo.in_pad if side == "in" else ldo.out_pad
            lim = limits[term.key]
            near = min(_cap_options(ldo, side), key=lambda o: (ps.pad_dist(static, po, o[1], pin), o[0]))[0]
            cap = static.footprints[near]
            found.append(
                Violation(
                    RULE_ID,
                    (fp.key, cap.key),
                    (fp.ref, cap.ref),
                    term.key,
                    measured,
                    mm_to_nm(float(lim.value)),
                    "mm",
                    pad_centre(fp, pin.pad, state.pose[ldo.row]),
                    cost=cost,
                    nets=(str(_net(static, pin)),),
                    limit_ref=lim,
                    extra={
                        "entry": eid,
                        "check": check,
                        "pin": f"{fp.ref}.{fp.pads[pin.pad].number}",
                        "cap": cap.ref,
                    },
                )
            )
        return found

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        _, checked, _ = _static_findings(static, placement, intent, ctx)
        return checked, len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        terms, _ = _terms(static, intent, ctx)
        return pt.make_state(static, placement, terms, ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, pt.GState)
        return pt.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, pt.GState)
        return pt.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        check = str(e.get("check"))
        if check in ("in_far", "out_far"):
            return (
                f"regulator {e.get('entry')}: nearest {'input' if check == 'in_far' else 'output'} capacitor {e.get('cap')} is {fmt_mm(v.measured)} mm "
                f"from {e.get('pin')} (limit {fmt_mm(v.limit or 0)} mm): place it at the pin."
            )
        if check == "flow":
            return (
                f"regulator {e.get('entry')} is {fmt_mm(v.measured)} mm from its nearest load but only "
                f"{fmt_mm(v.limit or 0)} mm from the noisy supply: move it toward the load."
            )
        return f"regulator {e.get('entry')}: {e.get('detail')}."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(PsuAnLdo())
