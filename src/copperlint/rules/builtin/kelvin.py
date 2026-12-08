"""KELVIN: sense connections are taken at the shunt pad, not from the current path upstream of it.

A shunt is a resistor of 0.1 ohm or less (read from its value) or an entry of the intent's ``kelvin`` list.
For each shunt pad the rule looks at the copper of the pad's net: the sense path from an IC pin (the
amplifier or ADC input) to the pad, and the current path from the pad to the nearest other pin on the net.
The shared length is how far the current path runs before the sense path joins it, counted from the pad
edge: a true Kelvin tap joins at the pad (0), a tap on the current track 3 mm upstream gives 3 mm. When the
net is a pour, the straight run through the pour from where the sense copper touches it to the pad counts.

An intent entry (``sense_pins`` at ``at_pins``) uses the same measure for a regulator feedback or sense
line taken at the load: the current path then starts at the load pin and ends at the regulator output.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule at
its start value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Any

from copperlint.copper import CopperModel, CopperPath, PadRef, Ring, point_segment_dist2
from copperlint.copper.kernels import isqrt_round
from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, as_map, fmt_mm, split_pin
from copperlint.rules.params import group_key, net_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "KELVIN"

PARAMS: Mapping[str, Param] = {
    "max_shunt_ohm": Param(
        0.1, "ohm", "provisional default: resistors up to this value are shunts", minimum=0.0
    ),
    "max_shared_mm": Param(
        0.2,
        "mm",
        "provisional default: how far the sense copper may share the current path, counted from the pad edge",
        minimum=0.0,
        keys=frozenset({"group", "net", "part"}),
        stricter="lower",
    ),
}

_POWER_TYPES = frozenset({"power_in", "power_out", "no_connect"})
_SUPPLY_FUNCTION = re.compile(r"^(A|D|P)?(V(DD|CC|SS|EE|BAT|IN|BUS)|GND)\w*$|^V[+-]$", re.IGNORECASE)


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


# --------------------------------------------------------------------------- values


def _multiplier(c: str) -> Decimal:
    if c in ("k", "K"):
        return Decimal(1000)
    if c == "m":
        return Decimal("0.001")
    if c == "M":
        return Decimal(1_000_000)
    return Decimal(1)


def parse_ohms(text: str) -> Decimal | None:
    """Resistance of a value field in ohm: ``0R01``, ``R010``, ``10m``, ``5mΩ``, ``0.005``, ``10mR``,
    ``4k7``, ``0.01 ohm``. The first word counts; ``None`` when it is not a resistance."""
    words = text.strip().split()
    if not words:
        return None
    word = words[0].rstrip(",;").replace("Ω", "").replace("Ω", "")
    tok = re.sub(r"(?i)ohms?$", "", word).replace(",", ".")
    m = re.fullmatch(r"(\d+)([RrKkMm])(\d+)", tok)
    if m:
        return Decimal(f"{m[1]}.{m[3]}") * _multiplier(m[2])
    m = re.fullmatch(r"[Rr](\d+)", tok)
    if m:
        return Decimal(f"0.{m[1]}")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([RrKkMm]?)[Rr]?", tok)
    if m:
        return Decimal(m[1]) * _multiplier(m[2])
    return None


# --------------------------------------------------------------------------- inputs


@dataclass(frozen=True, slots=True)
class _Job:
    """One measurement: sense pads of a net, the pads the sense line must be taken at, the current pads."""

    key: str
    """Discriminator prefix: the shunt footprint key, or the intent entry id."""
    net: str
    at: tuple[PadRef, ...]
    sense: tuple[PadRef, ...]
    power: tuple[PadRef, ...]
    keys: tuple[InstanceKey, ...] = ()
    """Instance keys of the job, most specific first: the intent entry or the shunt part, then the net."""


_NOT_FITTED = re.compile(r"(?i)\b(DNP|DNF|DNI|NC|NM|NF)\b|DO[_ -]?NOT|NOT[_ -]?(FITTED|MOUNT|POP)|^~$")


def _is_resistor(ref: str) -> bool:
    return bool(re.match(r"^R[A-Za-z]*\d", ref)) and not ref.upper().startswith(("RN", "RV", "RT", "RP"))


def _roles(facts: Mapping[str, Any]) -> dict[str, str]:
    return {str(c.get("id")): str(c.get("role", "")) for c in as_list(facts.get("components"))}


def _is_sense_pin(fp: Footprint, pad_index: int) -> bool:
    pad = fp.pads[pad_index]
    if pad.pintype is not None:
        return pad.pintype not in _POWER_TYPES
    return not (pad.pinfunction and _SUPPLY_FUNCTION.match(pad.pinfunction))


def _shunt_jobs(static: BoardStatic, model: CopperModel, ctx: RuleContext) -> list[_Job]:
    limit = Decimal(repr(float(ctx.param("max_shunt_ohm", PARAMS))))
    roles = _roles(ctx.facts)
    jobs: list[_Job] = []
    for row, fp in enumerate(static.footprints):
        if not _is_resistor(fp.ref):
            continue
        netted = [i for i, p in enumerate(fp.pads) if p.net is not None]
        if len(netted) not in (2, 4):
            continue
        text = fp.field("Value") or ""
        ohm = parse_ohms(text)
        if ohm is None:
            if text.strip() and len(netted) == 2 and not _NOT_FITTED.search(text):
                ctx.unknown(
                    f"{RULE_ID}:value_unparsed", f"{fp.ref}: value {text!r} is not a resistance", (fp.ref,)
                )
            continue
        if not 0 < ohm <= limit:
            continue
        by_net: dict[str, list[int]] = {}
        for i in netted:
            by_net.setdefault(str(fp.pads[i].net), []).append(i)
        for net in sorted(by_net):
            mine = by_net[net]
            at = tuple(PadRef(row, i) for i in mine)
            sense: list[PadRef] = []
            power: list[PadRef] = []
            for r in model.net_pads(net):
                if r.fp == row:
                    continue
                other = static.footprints[r.fp]
                if roles.get(other.key) == "ic" and _is_sense_pin(other, r.pad):
                    sense.append(r)
                else:
                    power.append(r)
            if not sense:
                continue  # not a sense shunt: an RC filter, a pull-down, a bleed resistor
            if not power:
                continue  # the net carries no current path to measure against
            jobs.append(_Job(fp.key, net, at, tuple(sense), tuple(power), (part_key(fp), net_key(net))))
    return jobs


def _pin(static: BoardStatic, intent: Mapping[str, Any], token: str) -> PadRef | None:
    ref, number = split_pin(token)
    row = resolve_token(static, intent, ref)
    if row is None:
        return None
    for i, pad in enumerate(static.footprints[row].pads):
        if pad.number == number:
            return PadRef(row, i)
    return None


def _intent_jobs(
    static: BoardStatic, model: CopperModel, intent: Mapping[str, Any], ctx: RuleContext
) -> list[_Job]:
    jobs: list[_Job] = []
    for entry in approved(intent, "kelvin"):
        eid = str(entry.get("id", ""))
        at = [_pin(static, intent, str(t)) for t in as_list(entry.get("at_pins"))]
        sense = [_pin(static, intent, str(t)) for t in as_list(entry.get("sense_pins"))]
        if any(r is None for r in at + sense) or not at or not sense:
            ctx.unknown(f"{RULE_ID}:pin_missing", f"kelvin entry {eid}: a pin was not found")
            continue
        at_refs = [r for r in at if r is not None]
        nets = {static.footprints[r.fp].pads[r.pad].net for r in at_refs}
        if len(nets) != 1 or None in nets:
            ctx.unknown(f"{RULE_ID}:pin_missing", f"kelvin entry {eid}: the at pins are not on one net")
            continue
        net = str(next(iter(nets)))
        mine = [r for r in sense if r is not None and model.pad_net(r) == net]
        if not mine:
            ctx.unknown(f"{RULE_ID}:pin_missing", f"kelvin entry {eid}: no sense pin is on net {net}")
            continue
        listed = set(at_refs) | set(mine)
        source = [
            r
            for r in model.net_pads(net)
            if r not in listed and static.footprints[r.fp].pads[r.pad].pintype == "power_out"
        ]
        if not source:
            ctx.unknown(f"{RULE_ID}:no_source", f"kelvin entry {eid}: no output pin found on net {net}")
            continue
        jobs.append(
            _Job(
                eid,
                net,
                tuple(at_refs),
                tuple(mine),
                tuple(source),
                (group_key(f"kelvin/{eid}"), net_key(net)),
            )
        )
    return jobs


# --------------------------------------------------------------------------- measure


def _ring_distance(p: tuple[int, int], ring: Ring) -> int:
    """Distance of a point from a ring (0 inside or on it), nm."""
    if ring.contains(p) >= 0:
        return 0
    best: Fraction | None = None
    for x0, y0, x1, y1 in ring.edge_list():
        d = point_segment_dist2(p, (x0, y0), (x1, y1))
        if best is None or d < best:
            best = d
    return 0 if best is None else isqrt_round(round(best))


@dataclass(frozen=True, slots=True)
class _Sigma:
    shared: int
    at: tuple[int, int]
    sense: PadRef
    at_pad: PadRef


def _sigma(model: CopperModel, job: _Job, sense: PadRef) -> _Sigma | str:
    graph = model.net(job.net)
    ps = graph.shortest_path(sense, job.at)
    if ps is None:
        return "unrouted"
    a_sense = ps.dst
    others = [r for r in job.at if r != a_sense]
    a_power = others[0] if others else a_sense
    pw = graph.shortest_path(a_power, job.power)
    if pw is None:
        return "unrouted"
    alias = {n: graph.nodes_of(a_power)[0] for n in graph.nodes_of(a_power)}
    ring = model.pad(a_power).ring
    shared = 0
    at = (pw.points[0].x, pw.points[0].y)
    hit = pp.shared_length(ps, pw, alias)
    if hit is not None:
        off, idx = hit
        shared = max(0, off - pp.inside_length(pw, ring))
        at = (pw.points[idx].x, pw.points[idx].y)
    shared += _zone_run(graph.nodes_of(a_sense), ps, pw, ring)
    return _Sigma(shared, at, sense, a_sense)


def _zone_run(a_nodes: Sequence[int], ps: CopperPath, pw: CopperPath, ring: Ring) -> int:
    """Straight runs of the sense path through a pour the current path also crosses (both inside one fill)."""
    islands = {s.item for s in pw.steps if s.kind == "zone"}
    total = 0
    for k, s in enumerate(ps.steps):
        if s.kind != "zone" or s.item not in islands:
            continue
        start = (ps.points[k].x, ps.points[k].y)
        total += _ring_distance(start, ring) if s.b in a_nodes else s.length
    return total


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 0 else 1_000_000)


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    """Findings, instances checked and the number of jobs."""
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    jobs = _shunt_jobs(static, model, ctx) + _intent_jobs(static, model, intent, ctx)
    found: list[Violation] = []
    checked = 0
    for job in jobs:
        worst: _Sigma | None = None
        failed = False
        for s in job.sense:
            got = _sigma(model, job, s)
            if isinstance(got, str):
                if not failed:
                    ctx.unknown(
                        f"{RULE_ID}:{got}", f"{job.key}: net {job.net} is not routed from sense to pad"
                    )
                    failed = True
                continue
            if worst is None or got.shared > worst.shared:
                worst = got
        if worst is None:
            continue
        checked += 1
        limit_ref = ctx.limit_for("max_shared_mm", PARAMS, job.keys)
        limit = mm_to_nm(float(limit_ref.value))
        if worst.shared <= limit:
            continue
        a = static.footprints[worst.at_pad.fp]
        s_fp = static.footprints[worst.sense.fp]
        a_tok = f"{a.ref}.{a.pads[worst.at_pad.pad].number}"
        s_tok = f"{s_fp.ref}.{s_fp.pads[worst.sense.pad].number}"
        found.append(
            Violation(
                RULE_ID,
                (a.key, s_fp.key),
                (a.ref, s_fp.ref),
                f"{job.key}|{static.footprints[job.at[0].fp].pads[job.at[0].pad].number}",
                worst.shared,
                limit,
                "mm",
                worst.at,
                cost=_cost(worst.shared, limit),
                nets=(job.net,),
                pins=(a_tok, s_tok),
                extra={"net": job.net, "pad": a_tok, "sense": s_tok},
                limit_ref=limit_ref,
            )
        )
    return found, checked, len(jobs)


class Kelvin:
    id = RULE_ID
    holds_routing = True  # delta_cost holds copper-dependent findings at their start value
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found, _, jobs = _evaluate(static, placement, routing, intent, ctx)
        if jobs == 0 and not ctx.unknowns:
            ctx.not_applicable("no current-sense shunt and no kelvin entry in the intent")
        return found

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return _Empty()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Zero: a placement move does not move copper, so the cost stays at its start value."""
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the (shunt or entry, net) measurements that could be made."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        return (
            f"{e.get('pad')}: the sense copper to {e.get('sense')} joins the {e.get('net')} current path "
            f"{fmt_mm(v.measured)} mm before the pad (limit {fmt_mm(v.limit or 0)} mm); "
            "route it from the pad's inner edge."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        return [
            FixAction(
                "reroute_hint",
                {
                    "net": str(e.get("net", "")),
                    "pin": str(e.get("sense", "")),
                    "start": str(e.get("pad", "")),
                },
            )
        ]


REGISTRY.register(Kelvin())
