"""The I-9 table as data: which router term may steer which reported quantity of which rule.

A router term lowers a quantity the lint reports, through that rule's own limit. Nothing else. This module
lists every allowed (rule, term kind) pair with the reported measure it steers and the rule parameters that
carry its limit, and checks the rules in a registry against it. Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from copperlint.rules.base import CopperShapingRule, CopperTerm, FieldSpec, NetSpec, PathSpec, Rule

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
        measure_fn="",
    ),
    TermRow(
        "CON-NET-VIAS",
        "path:vias",
        "vias of the entry's net (count)",
        "SOFT",
        (),
        "entry max_vias",
        measure_fn="_read",
    ),
    TermRow(
        "HS-BEND",
        "path:bends",
        "corner angle over the limit (per corner)",
        "SOFT",
        ("max_angle_deg",),
        measure_fn="_corners",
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
        "field:at_most",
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
        measure_fn="_min_gap",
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
    TermRow("TIMING-LEN", "net:skew", "skew (nm)", "HARD", ("max_skew_mm",), measure_fn="_measure"),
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
        if not row.limit_params and not row.limit_note:
            out.append(f"{row.rule}/{row.kind}: no limit source named")
    return out


def check_terms(rule: Rule, terms: Sequence[CopperTerm]) -> list[str]:
    """Problems of the terms one rule returned: the term must name the rule, and its kind must be a row."""
    allowed = {r.kind for r in rows_for(rule.id)}
    out: list[str] = []
    for t in terms:
        if t.rule != rule.id:
            out.append(f"{rule.id}: term names rule {t.rule!r}")
        k = term_kind(t)
        if k not in allowed:
            out.append(f"{rule.id}: term kind {k} is not in the I-9 table")
        if isinstance(t, NetSpec) and (t.what == "skew") != (k == "net:skew"):
            out.append(f"{rule.id}: inconsistent net term")
    return out


def check_registry(rules: Iterable[Rule]) -> list[str]:
    """Rules that implement ``CopperShapingRule`` without an I-9 row."""
    return [
        f"{r.id}: implements CopperShapingRule but has no I-9 row"
        for r in rules
        if isinstance(r, CopperShapingRule) and r.id not in TERM_RULE_IDS
    ]
