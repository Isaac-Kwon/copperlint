"""STAR-TIE: separate ground domains are tied together once, and the tie sits at the declared star point.

The intent's ``ground_domains`` entry names two or more domains (each a list of ground nets), the intended
bridge parts and the star point (a pin or a part, usually the converter). A tie element is a part with pads
on two of the domains: a declared bridge part, or an undeclared two-terminal passive (not a capacitor, which
passes only AC) with at most four connected pads. Converters, connectors and other active parts are not ties
(a cable shield that joins two domains off the board is not visible here).

Findings, per pair of domains: more than one tie element (each extra one is a second path for return
current), no tie when the entry declares a bridge (the domains float), a declared bridge part of the wrong
kind (``ferrite``, ``zero_ohm``, ``net_tie``), a tie declared as ``none`` that exists, and a tie further
from the star point than ``max_tie_dist_mm`` (pad-centre distance; the only placement-dependent term).

Netlist-level: needs no tracks.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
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
from copperlint.rules.builtin._prox import as_map, fmt_mm, pad_centre
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.builtin.kelvin import parse_ohms
from copperlint.rules.params import group_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "STAR-TIE"
TIE_ROLES = frozenset({"passive", "inductor", "unknown"})
MAX_TIE_PADS = 4
ZERO_OHM = 0.1

PARAMS: Mapping[str, Param] = {
    "max_tie_dist_mm": Param(
        5.0,
        "mm",
        "(heuristic) pad-centre distance of the tie from the star point; ADI MT-031 and Analog Dialogue "
        "'Staying Well Grounded' say the tie belongs at the converter / star point but give no distance",
        minimum=0.0,
        keys=frozenset({"part", "group"}),
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class _Tie:
    row: int
    declared: bool
    domains: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Pair:
    entry: mx.GroundDomain
    a: str
    b: str
    ties: tuple[_Tie, ...]


def _is_tie_candidate(fp: Footprint, role: str | None, declared: bool) -> bool:
    if declared:
        return True
    if mx.is_capacitor(fp.ref, role):
        return False
    return (role in TIE_ROLES) and sum(1 for p in fp.pads if p.net is not None) <= MAX_TIE_PADS


def _pairs(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[_Pair]:
    roles = mx.roles_of(ctx.facts)
    out: list[_Pair] = []
    for gd in mx.read_ground_domains(static, intent, ctx, RULE_ID):
        names = [n for n, _ in gd.domains]
        ties: list[_Tie] = []
        for row, fp in enumerate(static.footprints):
            declared = row in gd.bridge_rows
            if not _is_tie_candidate(fp, roles.get(fp.key), declared):
                continue
            touched = sorted({d for p in fp.pads if (d := gd.domain_of(p.net)) is not None})
            if len(touched) >= 2:
                ties.append(_Tie(row, declared, tuple(touched)))
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                mine = tuple(t for t in ties if a in t.domains and b in t.domains)
                out.append(_Pair(gd, a, b, mine))
    return out


def _kind_ok(fp: Footprint, kind: str, role: str | None) -> bool:
    value = (fp.field("Value") or "").lower()
    if kind == "ferrite":
        return fp.ref.upper().startswith(("FB", "L")) or "ferrite" in value or role == "inductor"
    if kind == "zero_ohm":
        ohm = parse_ohms(fp.field("Value") or "")
        return ohm is not None and float(ohm) <= ZERO_OHM or value.strip() in ("0", "jumper")
    if kind == "net_tie":
        return "nettie" in fp.lib_id.lower().replace("-", "").replace("_", "")
    return True


def _terms(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, pairs: list[_Pair]
) -> list[mp.Term]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    terms: list[mp.Term] = []
    seen: set[tuple[str, int]] = set()
    for pr in pairs:
        gd = pr.entry
        if gd.star_row is None:
            continue
        star = static.footprints[gd.star_row]
        star_pads = (
            (gd.star_pad.pad,)
            if gd.star_pad is not None
            else tuple(i for i, p in enumerate(star.pads) if p.net is not None)
        )
        for t in pr.ties:
            if (gd.id, t.row) in seen or t.row == gd.star_row:
                continue
            seen.add((gd.id, t.row))
            fp = static.footprints[t.row]
            tie_pads = tuple(i for i, p in enumerate(fp.pads) if gd.domain_of(p.net) is not None)
            options = tuple((t.row, i, gd.star_row, j) for i in tie_pads for j in star_pads)
            if not options:
                continue
            limit_ref = ctx.limit_for(
                "max_tie_dist_mm", PARAMS, (group_key(f"ground_domains/{gd.id}"), part_key(fp))
            )
            terms.append(
                mp.Term(
                    f"{gd.id}|{fp.ref}", options, mm_to_nm(float(limit_ref.value)), limit_ref, "tie_distance"
                )
            )
    return terms


class StarTie:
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
        pairs = _pairs(static, intent, ctx)
        if not pairs:
            ctx.not_applicable("no approved ground_domains entry with two domains on the board")
            return []
        roles = mx.roles_of(ctx.facts)
        pose = poses(placement)
        out: list[Violation] = []

        def where(t: _Tie | None, gd: mx.GroundDomain) -> tuple[int, int]:
            row = t.row if t is not None else gd.star_row
            if row is None:
                return (0, 0)
            fp = static.footprints[row]
            return pad_centre(fp, 0, pose[row]) if fp.pads else (pose[row][0], pose[row][1])

        for pr in pairs:
            gd = pr.entry
            n = len(pr.ties)
            declares = bool(gd.bridge_rows) or gd.bridge_kind not in (None, "none")
            base = f"{gd.id}|{pr.a}|{pr.b}"
            ids = tuple(static.footprints[t.row].key for t in pr.ties)
            refs = tuple(static.footprints[t.row].ref for t in pr.ties)
            if gd.bridge_kind == "none" and n >= 1:
                out.append(
                    Violation(
                        RULE_ID,
                        ids,
                        refs,
                        f"{base}|declared_none",
                        n,
                        0,
                        "count",
                        where(pr.ties[0], gd),
                        cost=float(n),
                        extra={
                            "entry": gd.id,
                            "a": pr.a,
                            "b": pr.b,
                            "problem": "declared_none",
                            "ties": list(refs),
                        },
                    )
                )
            elif n >= 2:
                out.append(
                    Violation(
                        RULE_ID,
                        ids,
                        refs,
                        f"{base}|multiple",
                        n,
                        1,
                        "count",
                        where(pr.ties[1], gd),
                        cost=float(n - 1),
                        extra={
                            "entry": gd.id,
                            "a": pr.a,
                            "b": pr.b,
                            "problem": "multiple",
                            "ties": list(refs),
                        },
                    )
                )
            elif n == 0 and declares and gd.bridge_kind != "none":
                out.append(
                    Violation(
                        RULE_ID,
                        (),
                        (),
                        f"{base}|missing",
                        0,
                        1,
                        "count",
                        where(None, gd),
                        cost=1.0,
                        extra={"entry": gd.id, "a": pr.a, "b": pr.b, "problem": "missing", "ties": []},
                    )
                )
            if gd.bridge_kind in ("ferrite", "zero_ohm", "net_tie"):
                for t in pr.ties:
                    fp = static.footprints[t.row]
                    if t.declared and not _kind_ok(fp, gd.bridge_kind, roles.get(fp.key)):
                        out.append(
                            Violation(
                                RULE_ID,
                                (fp.key,),
                                (fp.ref,),
                                f"{base}|{fp.ref}|kind",
                                1,
                                0,
                                "count",
                                where(t, gd),
                                cost=1.0,
                                extra={
                                    "entry": gd.id,
                                    "a": pr.a,
                                    "b": pr.b,
                                    "problem": "kind",
                                    "ties": [fp.ref],
                                    "kind": gd.bridge_kind,
                                },
                            )
                        )
        s = mp.make_state(static, placement, _terms(static, intent, ctx, pairs), ctx.weight)
        for term, d in zip(s.terms, s.dist, strict=True):
            if mp.cost_of(term, d) <= 0.0:
                continue
            gid, ref = term.key.split("|")
            row = next(i for i, f in enumerate(static.footprints) if f.ref == ref)
            star = next((p.entry.star_row for p in pairs if p.entry.id == gid), None)
            fp = static.footprints[row]
            out.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    f"{term.key}|far",
                    d,
                    term.limit,
                    "mm",
                    pad_centre(fp, 0, pose[row]) if fp.pads else (0, 0),
                    cost=mp.cost_of(term, d),
                    limit_ref=term.limit_ref,
                    extra={
                        "entry": gid,
                        "problem": "far",
                        "ties": [ref],
                        "star": static.footprints[star].ref if star is not None else "",
                    },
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
        """Instances are the domain pairs of the entries."""
        return len(_pairs(static, intent, ctx)), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return mp.make_state(
            static, placement, _terms(static, intent, ctx, _pairs(static, intent, ctx)), ctx.weight
        )

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, mp.PairState)
        return mp.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, mp.PairState)
        return mp.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        problem = e.get("problem")
        a, b = e.get("a"), e.get("b")
        ties = ", ".join(str(t) for t in e.get("ties", ()))
        if problem == "multiple":
            return f"{a} and {b} grounds are tied by {v.measured} parts ({ties}); keep one tie."
        if problem == "missing":
            return f"{a} and {b} grounds have no tie although the entry declares one."
        if problem == "declared_none":
            return f"{a} and {b} grounds are declared isolated but {ties} ties them."
        if problem == "kind":
            return f"{ties} is not a {e.get('kind')} part, the entry declares one."
        limit = fmt_mm(v.limit or 0)
        return f"{ties} is {fmt_mm(v.measured)} mm from the star point (limit {limit} mm)."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        if e.get("problem") == "far" and v.refs:
            return [
                FixAction(
                    "place_adjacent",
                    {"ref": v.refs[0], "target_ref": str(e.get("star", "")), "target_pin": ""},
                )
            ]
        return []


REGISTRY.register(StarTie())
