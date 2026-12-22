"""The I-9 table as data: which router term may steer which reported quantity of which rule.

A router term lowers a quantity the lint reports, through that rule's own limit. Nothing else. This module
lists every allowed (rule, term kind) pair with the reported measure it steers and the rule parameters that
carry its limit, and checks the rules in a registry against it. Pure: no I/O.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    CopperShapingRule,
    CopperTerm,
    FieldSpec,
    InstanceKey,
    NetSpec,
    PathSpec,
    Rule,
    RuleContext,
)

TermKind = str
"""One of ``field:at_most``, ``field:at_least``, ``path:length``, ``path:vias``, ``path:bends``, ``net:skew``,
``net:length``."""


@dataclass(frozen=True, slots=True)
class TermRow:
    """One allowed pair. ``measure`` names the reported quantity (``Violation.measured``) the term steers.

    ``limit_params`` are rule parameter names that must exist on the rule; ``limit_note`` describes a limit
    that is not a parameter (a per-entry value or a derived band), which the check cannot look up.
    """

    rule: str
    kind: TermKind
    measure: str
    tier: str
    limit_params: tuple[str, ...] = ()
    limit_note: str = ""
    limit_check: bool = True
    """False when the term's limit is derived, not the first limit parameter itself (see ``limit_note``)."""
    measure_fn: str = ""
    """Module-level callable in the rule's module that computes the measure apart from ``violations``; empty
    when the rule has none yet (its own task must split it out before a term lands)."""


def term_kind(term: CopperTerm) -> TermKind:
    if isinstance(term, FieldSpec):
        return f"field:{term.kind}"
    if isinstance(term, PathSpec):
        return f"path:{term.what}"
    return f"net:{term.what}"


I9_TERMS: Final[tuple[TermRow, ...]] = (
    TermRow(
        "ROUTE-VIA",
        "path:vias",
        "vias per routed connection (ppm)",
        "SOFT",
        ("max_vias_per_connection",),
        "limit = max_vias_per_connection x routed connections of the net (ctx.limit_for); reported as ppm",
        limit_check=False,
        measure_fn="",
    ),
    TermRow(
        "CON-NET-VIAS",
        "path:vias",
        "vias of the entry's net (count)",
        "SOFT",
        (),
        "entry max_vias",
        measure_fn="",
    ),
    TermRow(
        "HS-BEND",
        "path:bends",
        "corner angle over the limit (per corner)",
        "SOFT",
        ("max_angle_deg",),
        "limit is 0 grid corners over max_angle_deg",
        limit_check=False,
        measure_fn="_evaluate",
    ),
    TermRow(
        "MS-DIG-AWAY",
        "field:at_least",
        "coupled length of a digital net near analog copper (nm)",
        "SOFT",
        ("max_coupled_mm", "spacing_w"),
        measure_fn="_evaluate",
    ),
    TermRow(
        "HIZ-UNDER",
        "field:at_least",
        "other-net length under the hi-Z node (nm)",
        "SOFT",
        ("max_under_mm",),
        measure_fn="_evaluate",
    ),
    TermRow(
        "MS-CLK-ADC",
        "field:at_least",
        "clock coupled length at the minimum gap (nm)",
        "SOFT",
        ("max_coupled_mm", "min_gap_mm"),
        measure_fn="_evaluate",
    ),
    TermRow(
        "MS-CLK-ADC", "path:length", "clock length (nm)", "SOFT", ("max_length_mm",), measure_fn="_evaluate"
    ),
    TermRow("MS-CLK-ADC", "path:vias", "clock vias (count)", "SOFT", ("max_vias",), measure_fn="_evaluate"),
    TermRow(
        "HV-SPACE",
        "field:at_least",
        "gap between the pair on a layer (nm)",
        "SOFT",
        (),
        "IPC-2221 band, fab minimum",
        measure_fn="",
    ),
    TermRow(
        "NOISE-3W",
        "field:at_least",
        "parallel length within the spacing of an aggressor (nm)",
        "SOFT",
        ("max_parallel_mm", "spacing_w"),
        measure_fn="_measure",
    ),
    TermRow("TIMING-LEN", "net:length", "length (nm)", "HARD", ("max_length_mm",), measure_fn="_measure"),
    TermRow("TIMING-LEN", "net:skew", "skew (nm)", "HARD", ("max_skew_mm",), measure_fn=""),
    TermRow("DIFF-COUPLE", "net:skew", "skew (nm)", "SOFT", ("max_skew_mm",), measure_fn="_measure"),
)
"""Every term a rule may declare. Adding a row needs the rule to expose that measure."""

TERM_RULE_IDS: Final[frozenset[str]] = frozenset(r.rule for r in I9_TERMS)
"""Rules allowed to implement ``CopperShapingRule``. Key fields (ROUTE-OPEN, exact check) are not terms."""


def rows_for(rule_id: str) -> tuple[TermRow, ...]:
    return tuple(r for r in I9_TERMS if r.rule == rule_id)


def check_table(rules: Iterable[Rule]) -> list[str]:
    """Problems of the table against the rules: unknown rule, wrong tier, limit parameter the rule lacks."""
    by_id = {r.id: r for r in rules}
    out: list[str] = []
    seen: set[tuple[str, TermKind]] = set()
    for row in I9_TERMS:
        if (row.rule, row.kind) in seen:
            out.append(f"{row.rule}/{row.kind}: duplicate row")
        seen.add((row.rule, row.kind))
        rule = by_id.get(row.rule)
        if rule is None:
            out.append(f"{row.rule}/{row.kind}: rule is not registered")
            continue
        if rule.tier != row.tier:
            out.append(f"{row.rule}/{row.kind}: table says {row.tier}, rule is {rule.tier}")
        for p in row.limit_params:
            if p not in rule.params:
                out.append(f"{row.rule}/{row.kind}: rule has no parameter {p!r}")
        if row.measure_fn:
            mod = sys.modules.get(type(rule).__module__)
            if not callable(getattr(mod, row.measure_fn, None)):
                out.append(f"{row.rule}/{row.kind}: no callable {row.measure_fn!r} in the rule's module")
        if not row.limit_params and not row.limit_note:
            out.append(f"{row.rule}/{row.kind}: no limit source named")
    return out


def _limit_in_term_unit(rule: Rule, param: str, value: object) -> int | None:
    unit = rule.params[param].unit
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    if unit == "mm":
        return int(mm_to_nm(value))
    if unit == "count":
        return round(value)
    return None


def _term_limit(t: CopperTerm) -> int:
    return t.limit_nm if isinstance(t, FieldSpec) else t.limit


def check_terms(
    rule: Rule,
    terms: Sequence[CopperTerm],
    ctx: RuleContext | None = None,
    keys: Sequence[InstanceKey] = (),
) -> list[str]:
    """Problems of the terms one rule returned.

    Always: the term names the rule, its kind is a row, and a net term's tier equals the rule's tier (a SOFT
    rule's term is never priced HARD) and its groups make sense. With ``ctx``: the weight is the rule's own
    (``round(ctx.weight * 65536)``, SOFT only) and, for rows whose limit is a parameter, the term's limit is
    that parameter's value for ``keys`` as the rule itself resolves it.
    """
    rows = {r.kind: r for r in rows_for(rule.id)}
    out: list[str] = []
    for t in terms:
        if t.rule != rule.id:
            out.append(f"{rule.id}: term names rule {t.rule!r}")
        k = term_kind(t)
        row = rows.get(k)
        if row is None:
            out.append(f"{rule.id}: term kind {k} is not in the I-9 table")
            continue
        if isinstance(t, NetSpec):
            if t.tier.upper() != row.tier:
                out.append(f"{rule.id}: net term priced {t.tier.upper()} but the rule is {row.tier}")
            need = 2 if t.what == "skew" else 1
            if not t.groups or any(len(g) < need or len(set(g)) != len(g) for g in t.groups):
                out.append(f"{rule.id}: net term groups need at least {need} distinct nets each")
        if t.w_q16 <= 0:
            out.append(f"{rule.id}: term weight must be positive")
        if ctx is None:
            continue
        if row.tier == "SOFT" and t.w_q16 != round(ctx.weight * 65536):
            out.append(f"{rule.id}: term weight {t.w_q16} is not the rule weight")
        if row.limit_check and row.limit_params:
            p = row.limit_params[0]
            want = _limit_in_term_unit(rule, p, ctx.limit_for(p, rule.params, keys).value)
            if want is not None and _term_limit(t) != want:
                out.append(f"{rule.id}: term limit {_term_limit(t)} is not the rule's {p} ({want})")
    return out


def check_registry(rules: Iterable[Rule]) -> list[str]:
    """Rules that implement ``CopperShapingRule`` without an I-9 row."""
    return [
        f"{r.id}: implements CopperShapingRule but has no I-9 row"
        for r in rules
        if isinstance(r, CopperShapingRule) and r.id not in TERM_RULE_IDS
    ]
