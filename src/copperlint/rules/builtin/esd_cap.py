"""ESD-CAP: the capacitance of a protection part against the line capacitance budget of its interface.

A protection part loads the line it protects with its junction capacitance; a fast interface tolerates only
so much. The budget is a per-line value (``max_cap_pf`` on a net, pin or part; an interface profile writes it
for the lines it binds when the interface entry gives ``max_esd_cap_pf``). Without a budget a line is not
judged: vendors disagree on the numbers (one application note accepts up to 5 pF on USB 2.0 lines, SuperSpeed
arrays are 0.2 to 0.5 pF parts), so none is shipped.

The part's capacitance is read, in this order, from an approved ``part_cap_pf`` limit on the part (a value
the person took from the datasheet, with a citation), then from a part field named ``Cap_pF``,
``Capacitance_pF``, ``Ct_pF``, ``Cj_pF`` or ``Capacitance`` (a number in pF; a unit ``fF`` / ``pF`` / ``nF``
is honoured). A part with a budget on a pad and no capacitance is listed as unknown, never guessed.

Part data does not change with a placement move: ``delta_cost`` is zero.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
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
from copperlint.rules.builtin import _esd_lines as lines
from copperlint.rules.params import net_key, part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "ESD-CAP"
FIELDS: Final = ("Cap_pF", "Capacitance_pF", "Ct_pF", "Cj_pF", "Capacitance")
_VALUE_RE: Final = re.compile(r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*(f|p|n)?\s*F?\s*$", re.IGNORECASE)
_EXP: Final = {"f": -3, "p": 0, "n": 3, "": 0}  # powers of ten from the unit to pF

_KEYS3: Final[frozenset[KeyKind]] = frozenset({"net", "pin", "part"})
_KEYS1: Final[frozenset[KeyKind]] = frozenset({"part"})

PARAMS: Mapping[str, Param] = {
    "max_cap_pf": Param(
        0.0,
        "pF",
        "off by default: no budget ships; vendors and interface guides disagree (an interface profile writes "
        "the value its interface entry gives, per line)",
        minimum=0.0,
        keys=_KEYS3,
        stricter="lower",
    ),
    "part_cap_pf": Param(
        0.0,
        "pF",
        "instance only: the line capacitance of one protection part from its datasheet; overrides the part "
        "field. 0 = not stated",
        minimum=0.0,
        keys=_KEYS1,
        board=False,
    ),
}


def parse_pf(text: str, field_name: str) -> Decimal | None:
    """pF from a field text. A bare number counts as pF only in a field whose name says so (``*_pF``)."""
    m = _VALUE_RE.match(text)
    if m is None:
        return None
    unit = (m.group(2) or "").lower()
    unitless = not unit and "f" not in text.lower()
    if unitless and not field_name.lower().endswith("pf"):
        return None
    try:
        return Decimal(m.group(1).replace(",", ".")).scaleb(_EXP[unit])
    except InvalidOperation:
        return None


def part_capacitance_pf(fp: Footprint) -> tuple[Decimal, str] | None:
    for name in FIELDS:
        raw = fp.field(name)
        if raw:
            v = parse_pf(raw, name)
            if v is not None:
                return v, f"part field {name}"
    return None


def _ff(pf: Decimal | float) -> int:
    return round(Decimal(str(pf)) * 1000)


class EsdCap:
    id = RULE_ID
    holds_routing = False
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def _judge(
        self, static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext
    ) -> tuple[list[Violation], int] | None:
        outer = ctx
        ctx = with_overrides(ctx, static, intent, PARAMS)
        sc = lines.scope(static, intent, ctx)
        if not sc.protection:
            outer.not_applicable("the board has no protection part")
            return None
        fps = static.footprints
        out: list[Violation] = []
        judged = 0
        any_budget = False
        for row in sc.protection:
            fp = fps[row]
            budget_pads: list[tuple[int, str, Limit]] = []
            for pi, pad in enumerate(fp.pads):
                if pad.net is None or sc.kind(pad.net) in lines.NON_SIGNAL:
                    continue
                b = ctx.limit_for("max_cap_pf", PARAMS, [pin_key(fp, pi), part_key(fp), net_key(pad.net)])
                if float(b.value) > 0:
                    budget_pads.append((pi, pad.net, b))
            if not budget_pads:
                continue
            any_budget = True
            stated = ctx.limit_for("part_cap_pf", PARAMS, [part_key(fp)])
            cap: tuple[Decimal, str] | None
            if stated.layer == "instance" and float(stated.value) > 0:
                cap = (Decimal(str(stated.value)), f"limit {stated.entry}")
            else:
                cap = part_capacitance_pf(fp)
            if cap is None:
                outer.unknown(
                    f"{RULE_ID}:no_capacitance",
                    f"{fp.ref} has a capacitance budget on its line but no capacitance "
                    f"(part field {'/'.join(FIELDS)} or a part_cap_pf limit)",
                    (fp.ref,),
                )
                continue
            done: set[str] = set()
            for pi, net, b in budget_pads:
                if net in done:
                    continue  # an array part has one pad per line; two pads on one net count once
                done.add(net)
                judged += 1
                budget_ff, cap_ff = _ff(float(b.value)), _ff(cap[0])
                if cap_ff <= budget_ff:
                    continue
                over = cap_ff / budget_ff
                out.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        f"{pi}#{fp.pads[pi].number}|{net}",
                        round(over * 1_000_000),
                        1_000_000,
                        "ratio",
                        (0, 0),
                        cost=over - 1.0,
                        nets=(net,),
                        pins=(f"{fp.ref}.{fp.pads[pi].number}",),
                        extra={
                            "part": fp.ref,
                            "net": net,
                            "cap_pf": float(cap[0]),
                            "budget_pf": float(b.value),
                            "cap_source": cap[1],
                        },
                        limit_ref=b,
                    )
                )
        if not any_budget:
            outer.not_applicable("no line has a capacitance budget (max_cap_pf)")
            return None
        return out, judged

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        res = self._judge(static, intent, ctx)
        if res is None:
            return []
        out = res[0]
        # the position of a finding is the part's: attach it from the placement
        fixed: list[Violation] = []
        for v in out:
            row = static.index[v.ids[0]]
            fixed.append(
                Violation(
                    v.rule, v.ids, v.refs, v.discriminator, v.measured, v.limit, v.unit,
                    (int(placement.x[row]), int(placement.y[row])), cost=v.cost, nets=v.nets,
                    pins=v.pins, extra=v.extra, limit_ref=v.limit_ref,
                )
            )  # fmt: skip
        return fixed

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        res = self._judge(static, intent, ctx)
        return (0, 0) if res is None else (res[1], len(res[0]))

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return RuleState()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Zero: a part's capacitance does not depend on where it sits."""
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{e['part']} loads {e['net']} with {e['cap_pf']:g} pF ({e['cap_source']}); the budget of the "
            f"line is {e['budget_pf']:g} pF. Use a lower-capacitance protection part."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []  # swapping the part is a proposal to the human


REGISTRY.register(EsdCap())
