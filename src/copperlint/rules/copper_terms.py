"""The I-9 table as data: which router term may steer which reported quantity of which rule.

A router term lowers a quantity the lint reports, through that rule's own limit. Nothing else. This module
lists every allowed (rule, term kind) pair with the reported measure it steers and where its limit comes from,
and checks the rules in a registry and the terms one rule returns against it. Pure: no I/O.

A G1 field row names three things of the rule's module, so a term carries no copy of them:

- ``allow_param``: the parameter holding the length the lint allows inside the band;
- ``band_fn``: the module's ``band_nm(ctx, keys, w_a, w_b)``, the distance the lint compares, in the lint's
  own form (``band_form``: a capsule ``diameter`` or a centreline ``radius``);
- ``cost_fn``: the module's ``_cost(measured, limit)``, which the term's F3 must agree with.

A field row without ``band_fn`` builds no term.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType, ModuleType
from typing import Final, Literal, cast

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
"""One of ``field:at_most``, ``field:at_least``, ``path:length``, ``path:vias``, ``net:skew``,
``net:length``."""

BandForm = Literal["", "diameter", "radius"]
Role = Literal["aggressor", "victim"]

F3Fn = Callable[[int, int, int, int], int | None]
"""``f3(w_q16, x, limit, den)``: the router's rule-cost formula (``solver.route.key.f3``), passed in so the
rules package does not import the solver."""

MM: Final = 1_000_000
"""One millimetre in nm: the F3 probe point above the allowance."""

PAYER_DEFAULT: Final[Role] = "aggressor"
"""Which side of a (victim, aggressor) pair pays a G1 term; the other side is the field's source. Pending the
owner's answer, the aggressor yields (analog, victim and hi-Z nets are sources only, never lengthened)."""

FIELD_PAYER: Final[Mapping[str, Role]] = MappingProxyType(
    {"MS-DIG-AWAY": PAYER_DEFAULT, "MS-CLK-ADC": PAYER_DEFAULT, "NOISE-3W": PAYER_DEFAULT}
)
"""Payer side per G1 rule. A per-rule answer changes one line here."""

MARGIN_ERROR_PCT: Final = 8
"""Upper bound of the 3-4 chamfer distance error in percent (from memory, unverified; heuristic)."""


@dataclass(frozen=True, slots=True)
class TermRow:
    """One allowed pair. ``measure`` names the reported quantity (``Violation.measured``) the term steers.

    Path and net rows: ``limit_params`` are rule parameter names that must exist on the rule; ``limit_note``
    describes a limit that is not a parameter (a per-entry value or a derived band), which the check cannot
    look up. Field rows use ``allow_param`` / ``band_fn`` / ``band_form`` / ``cost_fn`` instead.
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
    allow_param: str = ""
    """Field rows: the parameter (mm) of the length allowed inside the band, the F3 limit."""
    band_fn: str = ""
    """Field rows: the module's band function; empty when the rule has no distance the router can pull on."""
    band_form: BandForm = ""
    cost_fn: str = ""
    """Field rows: the module's ``(measured, limit) -> float`` cost."""
    axis_only: bool = False
    """Field rows: the lint counts parallel runs only, so a move counts along the nearest source axis only."""
    area_sources: bool = True
    """Field rows: whether pads and other area copper may be a source (the lint judges them)."""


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
        "MS-DIG-AWAY",
        "field:at_least",
        "coupled length of a digital net near analog copper (nm)",
        "SOFT",
        measure_fn="_evaluate",
        allow_param="max_coupled_mm",
        band_fn="band_nm",
        band_form="diameter",
        cost_fn="_cost",
    ),
    TermRow(
        "HIZ-UNDER",
        "field:at_least",
        "other-net length under the hi-Z node (nm)",
        "SOFT",
        limit_note="no distance parameter: the lint grows the overlap by half a width",
        measure_fn="_evaluate",
        allow_param="max_under_mm",
    ),
    TermRow(
        "MS-CLK-ADC",
        "field:at_least",
        "clock coupled length at the minimum gap (nm)",
        "SOFT",
        measure_fn="_evaluate",
        allow_param="max_coupled_mm",
        band_fn="band_nm",
        band_form="diameter",
        cost_fn="_cost",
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
        limit_note="a pair clearance in the raster, not a field",
        measure_fn="",
    ),
    TermRow(
        "NOISE-3W",
        "field:at_least",
        "parallel length within the spacing of an aggressor (nm)",
        "SOFT",
        measure_fn="_measure",
        allow_param="max_parallel_mm",
        band_fn="band_nm",
        band_form="radius",
        cost_fn="_cost",
        axis_only=True,
        area_sources=False,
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


def field_roles(
    rule_id: str, victims: Iterable[str], aggressors: Iterable[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(payers, sources)`` of a G1 term of ``rule_id`` for one (victims, aggressors) split, sorted."""
    vic, agg = tuple(sorted(set(victims))), tuple(sorted(set(aggressors)))
    return (agg, vic) if FIELD_PAYER.get(rule_id, PAYER_DEFAULT) == "aggressor" else (vic, agg)


def term_band_nm(form: BandForm, lint_band: int, source: str, w_source_nm: int) -> int:
    """The field's centreline radius from the lint's band, one floor: half a ``diameter``, a ``radius`` as is.

    A store of area cells (``source == "cells"``) measures from the cells themselves, so it loses half the
    source width (heuristic, until a rule defines its own area band). Never negative.
    """
    r = lint_band // 2 if form == "diameter" else lint_band
    if source == "cells":
        r -= w_source_nm // 2
    return max(0, r)


def margin_floor_nm(band_nm: int, pitch_nm: int) -> int:
    """Smallest margin: one grid pitch plus the chamfer distance error on the band, at least 1 nm."""
    return max(1, pitch_nm + (band_nm * MARGIN_ERROR_PCT + 99) // 100)


def default_margin_nm(band_nm: int, pitch_nm: int) -> int:
    """Margin a builder uses when the owner gave none: half the band, never below the floor (heuristic)."""
    return max(margin_floor_nm(band_nm, pitch_nm), band_nm // 2)


def _module_of(rule: Rule) -> ModuleType | None:
    return sys.modules.get(type(rule).__module__)


def _callable_in(mod: ModuleType | None, name: str) -> bool:
    return bool(name) and callable(getattr(mod, name, None))


def check_table(rules: Iterable[Rule]) -> list[str]:
    """Problems of the table against the rules: unknown rule, wrong tier, a named parameter or callable the
    rule lacks."""
    by_id = {r.id: r for r in rules}
    out: list[str] = []
    seen: set[tuple[str, TermKind]] = set()
    for row in I9_TERMS:
        tag = f"{row.rule}/{row.kind}"
        if (row.rule, row.kind) in seen:
            out.append(f"{tag}: duplicate row")
        seen.add((row.rule, row.kind))
        rule = by_id.get(row.rule)
        if rule is None:
            out.append(f"{tag}: rule is not registered")
            continue
        if rule.tier != row.tier:
            out.append(f"{tag}: table says {row.tier}, rule is {rule.tier}")
        mod = _module_of(rule)
        for p in (*row.limit_params, *((row.allow_param,) if row.allow_param else ())):
            if p not in rule.params:
                out.append(f"{tag}: rule has no parameter {p!r}")
        if row.measure_fn and not _callable_in(mod, row.measure_fn):
            out.append(f"{tag}: no callable {row.measure_fn!r} in the rule's module")
        if row.kind.startswith("field:"):
            if row.limit_params:
                out.append(f"{tag}: a field row takes allow_param, not limit_params")
            if row.band_fn:
                if not row.allow_param:
                    out.append(f"{tag}: a field row with a band needs allow_param")
                if row.band_form not in ("diameter", "radius"):
                    out.append(f"{tag}: band_form must be diameter or radius")
                for name in (row.band_fn, row.cost_fn):
                    if not _callable_in(mod, name):
                        out.append(f"{tag}: no callable {name!r} in the rule's module")
            elif not row.limit_note:
                out.append(f"{tag}: a field row without band_fn must say why (limit_note)")
        elif not row.limit_params and not row.limit_note:
            out.append(f"{tag}: no limit source named")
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


def _check_field(
    rule: Rule,
    row: TermRow,
    t: FieldSpec,
    ctx: RuleContext | None,
    keys: Sequence[InstanceKey],
    pitch_nm: int | None,
    f3: F3Fn | None,
    victims: Collection[str] | None,
) -> list[str]:
    rid = rule.id
    out: list[str] = []
    if not row.band_fn:
        return [f"{rid}: {row.kind} builds no term ({row.limit_note})"]
    # Applicability: the term exists because nets are in scope, so both sides must resolve.
    if not t.nets or not t.source_nets:
        out.append(f"{rid}: field term needs at least one paying net and one source net")
    if len(set(t.nets)) != len(t.nets) or len(set(t.source_nets)) != len(t.source_nets):
        out.append(f"{rid}: field term lists a net twice")
    if set(t.nets) & set(t.source_nets):
        out.append(f"{rid}: a net both pays and sources the field")
    if not t.layers:
        out.append(f"{rid}: field term has no layer")
    if t.source == "cells" and not row.area_sources:
        out.append(f"{rid}: the lint does not judge area copper, so it is no source")
    if t.axis_only != row.axis_only:
        out.append(f"{rid}: axis_only is {t.axis_only}, the row says {row.axis_only}")
    if t.w_payer_nm <= 0 or t.w_source_nm <= 0:
        out.append(f"{rid}: field term widths must be positive")
    if t.band_nm < 0 or t.allow_nm < 0 or t.den_nm < 1:
        out.append(f"{rid}: band and allowance must be >= 0 and the denominator >= 1")
    floor = margin_floor_nm(t.band_nm, pitch_nm or 0)
    if t.margin_nm < floor:
        out.append(f"{rid}: margin {t.margin_nm} is below the floor {floor}")
    if victims is not None:
        role = FIELD_PAYER.get(rid, PAYER_DEFAULT)
        vic = set(victims)
        payers_ok = all((n in vic) == (role == "victim") for n in t.nets)
        sources_ok = all((n in vic) == (role == "aggressor") for n in t.source_nets)
        if not (payers_ok and sources_ok):
            out.append(f"{rid}: the {role} side must pay and the other side be the source")
    mod = _module_of(rule)
    cost = getattr(mod, row.cost_fn, None)
    if f3 is not None and callable(cost):
        x = t.allow_nm + MM
        got = f3(t.w_q16, x, t.allow_nm, t.den_nm)
        want = math.floor(t.w_q16 * cast(Callable[[int, int], float], cost)(x, t.allow_nm))
        if got is None or abs(got - want) > 1:
            out.append(f"{rid}: F3 gives {got} at allowance + 1 mm, the rule's cost gives {want}")
    if ctx is None:
        return out
    try:
        allow = int(mm_to_nm(float(ctx.limit_for(row.allow_param, rule.params, keys).value)))
        lint_band = int(getattr(mod, row.band_fn)(ctx, keys, t.w_payer_nm, t.w_source_nm))
    except (TypeError, ValueError) as exc:
        return [*out, f"{rid}: cannot resolve the rule's limits for these keys ({exc})"]
    if t.allow_nm != allow:
        out.append(f"{rid}: term allowance {t.allow_nm} is not the rule's {row.allow_param} ({allow})")
    band = term_band_nm(row.band_form, lint_band, t.source, t.w_source_nm)
    if t.band_nm != band:
        out.append(f"{rid}: term band {t.band_nm} is not the rule's {row.band_fn} as a radius ({band})")
    return out


def check_terms(
    rule: Rule,
    terms: Sequence[CopperTerm],
    ctx: RuleContext | None = None,
    keys: Sequence[InstanceKey] = (),
    *,
    pitch_nm: int | None = None,
    f3: F3Fn | None = None,
    victims: Collection[str] | None = None,
) -> list[str]:
    """Problems of the terms one rule returned (one call per instance key group).

    Always: the term names the rule, its kind is a row, a net term's tier equals the rule's tier (a SOFT
    rule's term is never priced HARD) and its groups make sense; a field term has a band function in its row,
    both a paying and a source net, consistent flags and a margin at least ``margin_floor_nm`` (with the grid
    pitch when ``pitch_nm`` is given). With ``f3``: the term's F3 agrees with the rule's ``_cost`` one
    millimetre over the allowance, within 1 LSB. With ``victims``: the payer side is the one ``FIELD_PAYER``
    names. With ``ctx``: the weight is the rule's own (``round(ctx.weight * 65536)``, SOFT only), a field
    term's allowance is the rule's ``allow_param`` and its band the rule's ``band_fn`` for its widths, and a
    path or net term's limit is the first limit parameter, each as the rule itself resolves it for ``keys``.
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
        if t.w_q16 <= 0:
            out.append(f"{rule.id}: term weight must be positive")
        if ctx is not None and row.tier == "SOFT" and t.w_q16 != round(ctx.weight * 65536):
            out.append(f"{rule.id}: term weight {t.w_q16} is not the rule weight")
        if isinstance(t, FieldSpec):
            out.extend(_check_field(rule, row, t, ctx, keys, pitch_nm, f3, victims))
            continue
        if isinstance(t, NetSpec):
            if t.tier.upper() != row.tier:
                out.append(f"{rule.id}: net term priced {t.tier.upper()} but the rule is {row.tier}")
            need = 2 if t.what == "skew" else 1
            if not t.groups or any(len(g) < need or len(set(g)) != len(g) for g in t.groups):
                out.append(f"{rule.id}: net term groups need at least {need} distinct nets each")
        if ctx is not None and row.limit_check and row.limit_params:
            p = row.limit_params[0]
            want = _limit_in_term_unit(rule, p, ctx.limit_for(p, rule.params, keys).value)
            if want is not None and t.limit != want:
                out.append(f"{rule.id}: term limit {t.limit} is not the rule's {p} ({want})")
    return out


def check_registry(rules: Iterable[Rule]) -> list[str]:
    """Rules that implement ``CopperShapingRule`` without an I-9 row."""
    return [
        f"{r.id}: implements CopperShapingRule but has no I-9 row"
        for r in rules
        if isinstance(r, CopperShapingRule) and r.id not in TERM_RULE_IDS
    ]
