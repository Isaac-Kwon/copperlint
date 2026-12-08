# ruff: noqa: E501
"""ACNET-CHECK: an AC-coupling network (series capacitor with a bias resistor to a reference) is complete,
biased to the right reference, has a corner below the signal band, and sits at the declared end.

It is not an input filter: a series capacitor with a bias resistor is a high-pass, and judging it as the
fly-wheel RC of a converter input (PROX-CRIT) reports a false distance. The ``ac_couplings`` entry names the
capacitor (``cap``), the bias resistors (``bias_parts``), the reference they return to (``bias_net``), and
optionally the pin the capacitor belongs at (``end_pin``) and the lowest signal frequency (``min_signal_hz``).

Findings:

* ``bias_missing``: none of the bias parts joins a net of the capacitor to ``bias_net``; the converter side
  of the capacitor floats at DC;
* ``bias_wrong``: a declared bias part does not join a net of the capacitor to ``bias_net`` (it ends on
  another net);
* ``corner``: the corner ``1 / (2 pi R C)`` of the capacitor and the parallel bias resistors is more than
  ``min_signal_hz / corner_ratio`` (default ratio 3, heuristic); component values come from the value
  fields. Not judged without ``min_signal_hz`` (an unknown asks for it) or when a value does not parse;
* ``position``: the capacitor is farther than ``max_dist_mm`` from ``end_pin``; judged only when the entry
  or a limit gives the distance (no source names one, the default of 5 mm is only the suggested value).

The corner formula is the first-order high-pass cut-off; ratio and distance are not from a source.
Placement-dependent only for ``position`` (exact ``delta_cost``); the other checks read the netlist.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.intent.facts import parse_capacitance
from copperlint.rules.base import (
    Delta,
    FixAction,
    KeyKind,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _mixed_pairs as mp
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, as_map, fmt_mm, pad_centre
from copperlint.rules.builtin._routed import pad_ref_of_pin
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.builtin.kelvin import parse_ohms
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "ACNET-CHECK"
PPM = 1_000_000
_KEYS: frozenset[KeyKind] = frozenset({"group"})
PARAMS: Mapping[str, Param] = {
    "corner_ratio": Param(
        3.0,
        "ratio",
        "(heuristic) the corner must lie at least this many times below the lowest signal frequency",
        minimum=1.0,
        keys=_KEYS,
        stricter="higher",
    ),
    "max_dist_mm": Param(
        5.0,
        "mm",
        "largest pad distance of the coupling capacitor from its declared end pin; required input (5 mm suggested), not judged without it",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


def _terms(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[mp.Term]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    out: list[mp.Term] = []
    for n, e in enumerate(approved(intent, "ac_couplings")):
        eid = str(e.get("id", f"ac{n}"))
        cap = resolve_token(static, intent, str(e.get("cap", "")))
        end, _ = pad_ref_of_pin(static, intent, str(e["end_pin"])) if e.get("end_pin") else (None, None)
        if cap is None or end is None:
            continue
        pads = [i for i, p in enumerate(static.footprints[cap].pads) if p.net is not None]
        options = tuple((cap, i, end.fp, end.pad) for i in pads)
        if not options:
            continue
        lim = ctx.limit_for("max_dist_mm", PARAMS, [group_key(f"ac_couplings/{eid}")])
        if lim.layer == "default":
            continue  # no source gives a distance: the owner's number, not judged without it
        out.append(mp.Term(f"{eid}|position", options, mm_to_nm(float(lim.value)), lim, "position"))
    return out


def _corner_hz(r_ohm: list[Decimal], c_farad: Decimal) -> float | None:
    if not r_ohm or any(r <= 0 for r in r_ohm) or c_farad <= 0:
        return None
    r = 1.0 / math.fsum(1.0 / float(x) for x in r_ohm)
    return 1.0 / (2.0 * math.pi * r * float(c_farad))


def _static_findings(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    pose = poses(placement)
    found: list[Violation] = []
    checked = 0
    entries = 0
    for n, e in enumerate(approved(intent, "ac_couplings")):
        eid = str(e.get("id", f"ac{n}"))
        cap = resolve_token(static, intent, str(e.get("cap", "")))
        if cap is None:
            ctx.unknown(f"{RULE_ID}:token", f"ac_couplings/{eid}: cap {e.get('cap')!r} names no single part")
            continue
        bias_net = str(e.get("bias_net"))
        cfp = static.footprints[cap]
        cap_nets = sorted({p.net for p in cfp.pads if p.net is not None})
        if len(cap_nets) != 2:
            ctx.unknown(f"{RULE_ID}:cap_nets", f"ac_couplings/{eid}: {cfp.ref} does not join two nets")
            continue
        entries += 1
        at = pad_centre(cfp, 0, pose[cap]) if cfp.pads else (0, 0)

        def add(
            check: str,
            measured: int,
            limit: int,
            unit: str,
            cost: float,
            detail: str,
            extra: dict[str, Any] | None = None,
            limit_ref: Any = None,
            eid: str = eid,
            at: tuple[int, int] = at,
            cfp: Footprint = cfp,
            cap_nets: list[str] = cap_nets,
        ) -> None:
            found.append(
                Violation(
                    RULE_ID,
                    (cfp.key,),
                    (cfp.ref,),
                    f"{eid}|{check}",
                    measured,
                    limit,
                    "ratio" if unit == "ratio" else "count",
                    at,
                    cost=cost,
                    nets=tuple(cap_nets),
                    extra={"entry": eid, "check": check, "detail": detail, **(extra or {})},
                    limit_ref=limit_ref,
                )
            )

        joined: list[int] = []
        checked += 1
        for tok in as_list(e.get("bias_parts")):
            row = resolve_token(static, intent, str(tok))
            if row is None:
                ctx.unknown(f"{RULE_ID}:token", f"ac_couplings/{eid}: bias part {tok!r} names no single part")
                continue
            nets = {p.net for p in static.footprints[row].pads if p.net is not None}
            if bias_net in nets and nets & set(cap_nets) and len(nets) == 2:
                joined.append(row)
            else:
                checked += 1
                add(
                    "bias_wrong",
                    1,
                    0,
                    "count",
                    1.0,
                    f"{static.footprints[row].ref} does not join a net of {cfp.ref} to {bias_net}",
                    {"part": static.footprints[row].ref},
                )
        if not joined:
            if not any(f.discriminator == f"{eid}|bias_wrong" for f in found):
                add("bias_missing", 1, 0, "count", 1.0, f"no bias part joins {cfp.ref} to {bias_net}")
            continue
        checked += 1
        fmin = e.get("min_signal_hz")
        c_val = parse_capacitance(cfp.field("Value"))
        r_vals = [parse_ohms(static.footprints[r].field("Value") or "") for r in joined]
        if not isinstance(fmin, (int, float)) or isinstance(fmin, bool):
            ctx.unknown(
                f"{RULE_ID}:min_signal_hz_missing",
                f"ac_couplings/{eid}: give min_signal_hz (the lowest frequency that must pass) to judge the corner",
            )
            continue
        if c_val is None or any(r is None for r in r_vals):
            ctx.unknown(
                f"{RULE_ID}:value", f"ac_couplings/{eid}: capacitor or bias resistor value does not parse"
            )
            continue
        corner = _corner_hz([r for r in r_vals if r is not None], c_val)
        if corner is None:
            ctx.unknown(f"{RULE_ID}:value", f"ac_couplings/{eid}: a value is zero")
            continue
        ratio = ctx.limit_for("corner_ratio", PARAMS, [group_key(f"ac_couplings/{eid}")])
        allowed = float(fmin) / float(ratio.value)
        measured = round(corner / allowed * PPM)
        if measured > PPM:
            add(
                "corner",
                measured,
                PPM,
                "ratio",
                (measured - PPM) / PPM,
                f"corner {corner:.3g} Hz is above {allowed:.3g} Hz",
                {"corner_hz": round(corner, 3), "allowed_hz": round(allowed, 3)},
                ratio,
            )
    return found, checked, entries


class AcnetCheck:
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
            ctx.not_applicable("no approved ac_couplings entry whose capacitor joins two nets")
            return found
        pose = poses(placement)
        state = mp.make_state(static, placement, _terms(static, intent, ctx), ctx.weight)
        for term, d in zip(state.terms, state.dist, strict=True):
            if mp.cost_of(term, d) <= 0.0:
                continue
            eid = term.key.split("|")[0]
            row = term.options[0][0]
            fp = static.footprints[row]
            found.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    term.key,
                    d,
                    term.limit,
                    "mm",
                    pad_centre(fp, 0, pose[row]) if fp.pads else (0, 0),
                    cost=mp.cost_of(term, d),
                    limit_ref=term.limit_ref,
                    extra={"entry": eid, "check": "position"},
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
        return checked + len(_terms(static, intent, ctx)), len(violations)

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
        if check == "position":
            return (
                f"coupling capacitor of {e.get('entry')} is {fmt_mm(v.measured)} mm from its end pin "
                f"(limit {fmt_mm(v.limit or 0)} mm): place it at the pin."
            )
        return f"AC coupling {e.get('entry')}: {e.get('detail')}."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(AcnetCheck())
