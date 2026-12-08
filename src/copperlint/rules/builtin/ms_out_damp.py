# ruff: noqa: E501
"""MS-OUT-DAMP: each digital data output of a converter has a series damping resistor next to the pin.

For every ``output_pins`` pin of an approved ``data_converters`` entry the rule looks for a series resistor:
a two-pad resistor with one pad on the pin's net and the other on another signal net. Findings:

* ``missing``: no such resistor (the output drives its line directly);
* ``far``: the nearest one is more than ``max_dist_mm`` from the pin (pad-centre distance, through the board
  for parts on opposite sides): the line between the pin and the resistor is the part that radiates;
* ``value``: the resistor's value is outside ``min_ohm`` .. ``max_ohm``.

Source: the practice is in converter data sheets, for example TI ADC3641 / ADC3642 / ADC3643 (SBAS886A,
layout guidelines): "A 20 ohm series isolation resistor should be used on each CMOS output and placed close
the digital output". The resistor value depends on the line and the part, the distance is not given: the
value range and the 3 mm distance are heuristics; the entry's ``max_output_resistor_mm`` and a limit per pin
override the distance. ``missing`` and ``value`` read the netlist; ``far`` is placement-dependent with an
exact ``delta_cost``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _mixed_pairs as mp
from copperlint.rules.builtin._prox import as_map, facts_nets, fmt_mm, pad_centre
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.builtin.kelvin import parse_ohms
from copperlint.rules.params import group_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "MS-OUT-DAMP"
_RES = re.compile(r"^R[A-Za-z]*\d", re.IGNORECASE)
_KEYS: frozenset[KeyKind] = frozenset({"pin", "group"})
PARAMS: Mapping[str, Param] = {
    "max_dist_mm": Param(
        3.0,
        "mm",
        "(heuristic) largest pad distance of the series resistor from the converter output pin; the data "
        "sheet says 'placed close' (TI SBAS886A) and gives no distance",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_ohm": Param(
        10.0,
        "ohm",
        "(heuristic) smallest series value; TI SBAS886A names 20 ohm for CMOS outputs",
        minimum=0.0,
    ),
    "max_ohm": Param(
        100.0,
        "ohm",
        "(heuristic) largest series value before the resistor and the line capacitance slow the edge too much",
        minimum=0.0,
    ),
}


def _dampers(static: BoardStatic, kinds: Mapping[str, str], pad_net: str, skip: int) -> list[tuple[int, int]]:
    """``(row, pad on the pin's net)`` of every series resistor on the net."""
    out: list[tuple[int, int]] = []
    for row, fp in enumerate(static.footprints):
        if row == skip or not _RES.match(fp.ref):
            continue
        netted = [i for i, p in enumerate(fp.pads) if p.net is not None]
        if len(netted) != 2:
            continue
        a, b = netted
        for mine, other in ((a, b), (b, a)):
            n = fp.pads[other].net
            if fp.pads[mine].net == pad_net and n != pad_net and kinds.get(n or "", "signal") == "signal":
                out.append((row, mine))
    return out


def _outputs(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext
) -> list[tuple[mx.Converter, int, str, list[tuple[int, int]], tuple[InstanceKey, ...]]]:
    kinds = facts_nets(ctx.facts)
    out: list[tuple[mx.Converter, int, str, list[tuple[int, int]], tuple[InstanceKey, ...]]] = []
    for c in mx.read_converters(static, intent, ctx, RULE_ID):
        for ref in c.output:
            net = static.footprints[ref.fp].pads[ref.pad].net
            if net is None:
                continue
            keys = (pin_key(static.footprints[ref.fp], ref.pad), group_key(f"data_converters/{c.id}"))
            out.append((c, ref.pad, net, _dampers(static, kinds, net, c.row), keys))
    return out


def _terms(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[mp.Term]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    terms: list[mp.Term] = []
    for c, pad, _net, dampers, keys in _outputs(static, intent, ctx):
        if not dampers:
            continue
        lim = ctx.limit_for("max_dist_mm", PARAMS, keys)
        options = tuple((r, p, c.row, pad) for r, p in dampers)
        fp = static.footprints[c.row]
        terms.append(
            mp.Term(f"{c.id}|{fp.pads[pad].number}|far", options, mm_to_nm(float(lim.value)), lim, "far")
        )
    return terms


class MsOutDamp:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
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
        outs = _outputs(static, intent, ctx)
        if not outs:
            ctx.not_applicable("no approved data_converters entry names output_pins that sit on a net")
            return []
        ctx = with_overrides(ctx, static, intent, PARAMS)
        pose = poses(placement)
        lo, hi = float(ctx.param("min_ohm", PARAMS)), float(ctx.param("max_ohm", PARAMS))
        found: list[Violation] = []
        for c, pad, net, dampers, _keys in outs:
            fp = static.footprints[c.row]
            pin = f"{fp.ref}.{fp.pads[pad].number}"
            at = pad_centre(fp, pad, pose[c.row])
            if not dampers:
                found.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        f"{c.id}|{fp.pads[pad].number}|missing",
                        1,
                        0,
                        "count",
                        at,
                        cost=1.0,
                        nets=(net,),
                        pins=(pin,),
                        extra={"converter": c.id, "check": "missing", "pin": pin},
                    )
                )
                continue
            for row, _p in dampers:
                rfp = static.footprints[row]
                ohm = parse_ohms(rfp.field("Value") or "")
                if ohm is None:
                    ctx.unknown(
                        f"{RULE_ID}:value", f"{rfp.ref}: value {rfp.field('Value')!r} is not a resistance"
                    )
                    continue
                v = float(ohm)
                if lo <= v <= hi:
                    continue
                bound = lo if v < lo else hi
                found.append(
                    Violation(
                        RULE_ID,
                        (rfp.key,),
                        (rfp.ref,),
                        f"{c.id}|{fp.pads[pad].number}|value|{rfp.ref}",
                        round(v),
                        round(bound),
                        "none",
                        pad_centre(rfp, 0, pose[row]) if rfp.pads else at,
                        cost=abs(v - bound) / bound if bound > 0 else 1.0,
                        nets=(net,),
                        pins=(pin,),
                        extra={"converter": c.id, "check": "value", "pin": pin, "resistor": rfp.ref},
                    )
                )
        state = mp.make_state(static, placement, _terms(static, intent, ctx), ctx.weight)
        for term, d in zip(state.terms, state.dist, strict=True):
            if mp.cost_of(term, d) <= 0.0:
                continue
            cid, num, _ = term.key.split("|")
            ra, pa, rb, _pb = mp.distance(static, term, pose)[1]
            rfp = static.footprints[ra]
            found.append(
                Violation(
                    RULE_ID,
                    (rfp.key,),
                    (rfp.ref,),
                    term.key,
                    d,
                    term.limit,
                    "mm",
                    pad_centre(rfp, pa, pose[ra]),
                    cost=mp.cost_of(term, d),
                    pins=(f"{static.footprints[rb].ref}.{num}",),
                    extra={
                        "converter": cid,
                        "check": "far",
                        "pin": f"{static.footprints[rb].ref}.{num}",
                        "resistor": rfp.ref,
                    },
                    limit_ref=term.limit_ref,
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
        # per output pin two judgments: the resistor's presence and place, and its value
        return 2 * len(_outputs(static, intent, ctx)), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return mp.make_state(static, placement, _terms(static, intent, ctx), ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, mp.PairState)
        return mp.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, mp.PairState)
        return mp.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        check = e.get("check")
        if check == "missing":
            return f"converter output {e.get('pin')} has no series resistor: add one next to the pin."
        if check == "far":
            return (
                f"series resistor {e.get('resistor')} is {fmt_mm(v.measured)} mm from {e.get('pin')} "
                f"(limit {fmt_mm(v.limit or 0)} mm): place it at the pin."
            )
        return (
            f"series resistor {e.get('resistor')} of {e.get('pin')} is {v.measured} ohm: outside the range."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        if e.get("check") == "far" and v.refs:
            ref, _, pad = str(e.get("pin", "")).partition(".")
            return [FixAction("place_adjacent", {"ref": v.refs[0], "target_ref": ref, "target_pin": pad})]
        return []


REGISTRY.register(MsOutDamp())
