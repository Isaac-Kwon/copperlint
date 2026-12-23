"""The I-9 table as data: which router term may steer which reported quantity of which rule.

A router term lowers a quantity the lint reports, through that rule's own limit. Nothing else. This module
lists every allowed (rule, term kind) pair with the reported measure it steers and where its limit comes from,
and checks the rules in a registry and the terms one rule returns against it. Pure: no I/O.

A G1 field row names three things of the rule's module, so a term carries no copy of them:

- ``allow_param``: the parameter holding the length the lint allows inside the band;
- ``band_fn``: the module's ``band_nm(ctx, keys, w_a, w_b)``, the distance the lint compares, in the lint's
  own form (``band_form``: a capsule ``diameter`` or a centreline ``radius``);
- ``cost_fn``: the module's ``_cost(measured, limit)``, which the term's F3 must agree with;
- ``keys_fn``: the module's function that gives the instance keys the lint resolves those limits with, for
  one (victim, aggressor) pair (``pair_keys``) or one clock link (``link_keys``).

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
``net:length``, ``zone:inside``, ``zone:cross``, ``ref:gap``, ``ref:via``, ``ref:layer``. A ``zone`` row is
no term a rule declares: the router builds the zone itself (``solver.route.zones``) from the rule's own
measure, walls the net there or prices it, and puts the rule's reported cost into ``soft`` (``zone:inside``:
the length inside a region; ``zone:cross``: the crossings of a region's outline). A ``ref`` row is the same
for the reference-plane prices (``solver.route.refs``): built from the rule's own scope and parameters,
prices only, for the fast and medium nets the rule judges while a zone is built."""

BandForm = Literal["", "diameter", "radius"]
Role = Literal["aggressor", "victim"]
PayerUnit = Literal["net", "link"]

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
    area_sources: bool = False
    """Field rows: whether pads and other area copper may be a source. Only once a rule judges area copper;
    the three field rules measure track, arc and via copper only."""
    keys_fn: str = ""
    """Field rows: the module's key function, ``pair_keys(victim, aggressor)`` or, for a link row,
    ``link_keys(clock, load_net)``."""
    per_layer: bool = False
    """Field rows: the lint applies the allowance per (pair, layer), so a term names exactly one layer."""
    payer_unit: PayerUnit = "net"
    """Field rows: ``net`` when the lint measures each paying net alone against the allowance; ``link`` when
    it sums the coupled length over the nets of one clock link (source to load through a series part), so
    the term's payers are exactly that link's nets and ``soft`` sums F10 over them before F3."""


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
        keys_fn="pair_keys",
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
        keys_fn="link_keys",
        payer_unit="link",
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
        keys_fn="pair_keys",
        axis_only=True,
        per_layer=True,
    ),
    TermRow("TIMING-LEN", "net:length", "length (nm)", "HARD", ("max_length_mm",), measure_fn="_measure"),
    TermRow("TIMING-LEN", "net:skew", "skew (nm)", "HARD", ("max_skew_mm",), measure_fn=""),
    TermRow("DIFF-COUPLE", "net:skew", "skew (nm)", "SOFT", ("max_skew_mm",), measure_fn="_measure"),
    TermRow(
        "PART-AD",
        "zone:inside",
        "length of a foreign net inside the partition region (nm)",
        "SOFT",
        ("min_net_inside_mm",),
        "zone wall or price on the region; soft gets 1 + length / L0 past min_net_inside_mm, times the "
        "weight",
        measure_fn="length_in",
    ),
    TermRow(
        "AN-DIG-UNDER",
        "zone:inside",
        "digital length inside the body courtyard (nm)",
        "SOFT",
        ("max_under_mm",),
        "zone wall or price on the body; soft gets F3 past max_under_mm over max(max_under_mm, 1 mm)",
        measure_fn="_evaluate",
    ),
    TermRow(
        "PART-CROSS",
        "zone:cross",
        "crossings of a partition's outline outside the crossing windows (count)",
        "SOFT",
        ("min_excursion_mm",),
        "gate wall or price on the cells from which a move leaves the region outside a window; soft gets "
        "the weight per crossing outside the windows, counted with min_excursion_mm as the rule folds "
        "(checks outside, unzoned and foreign: none of them has an allowance, so the limit is 0; "
        "max_crossings limits the crossings inside the windows, which the router neither walls nor prices)",
        limit_check=False,
        measure_fn="crossings",
    ),
    TermRow(
        "RET-PATH",
        "ref:gap",
        "length of a run over a gap in the reference plane (nm)",
        "SOFT",
        ("min_void_run_mm", "min_ref_coverage"),
        "price on track cells over no plane-zone outline of a qualifying adjacent layer, or on a border "
        "between two plane nets; soft gets per run (it ends at the path's ends and vias) the rule's cost "
        "of its length, without the steps within escape_mm plus a via radius of those ends and vias: a run "
        "between two plane islands (a split or slot) the weight plus F3 of the length over "
        "min_void_run_mm; a run over a void (one island on both sides, or a run that reaches an end or a "
        "via) F3 alone, and only from min_void_run_mm on",
        measure_fn="judged_nets",
    ),
    TermRow(
        "RET-VIA",
        "ref:via",
        "distance to the needed return via (nm)",
        "SOFT",
        ("max_return_via_mm", "min_return_vias"),
        "price on a via between two referenced layers that share no reference; soft gets the weighted "
        "distance over the radius where fewer than min_return_vias lie within it (twice when too few exist)",
        measure_fn="judged_nets",
    ),
    TermRow(
        "STACK-REF",
        "ref:layer",
        "judged length on a layer with no reference plane (nm)",
        "SOFT",
        ("min_run_mm", "min_ref_coverage"),
        "price on a via landing on a track layer with no qualifying adjacent plane; not in soft (the rule "
        "reports one cost per layer over all its nets)",
        limit_check=False,
        measure_fn="judged_nets",
    ),
)
"""Every term a rule may declare, and the zones the router builds from a rule's measure. Adding a row needs
the rule to expose that measure."""

TERM_RULE_IDS: Final[frozenset[str]] = frozenset(r.rule for r in I9_TERMS)
"""Rules allowed to implement ``CopperShapingRule``. Key fields (ROUTE-OPEN, exact check) are not terms."""

BUILT_KINDS: Final = ("zone", "ref")
"""The row families the router builds today (``solver.route.zones``, ``solver.route.refs``); no rule
declares a ``field``, ``path`` or ``net`` term yet."""

ROUTER_BUILT: Final[frozenset[str]] = frozenset(
    r.rule for r in I9_TERMS if r.kind.split(":")[0] in BUILT_KINDS
)
"""Rules whose router term exists: a routing entry's ``terms`` switch acts on these and on no other."""


def crossing_limit(rule_id: str) -> int | None:
    """The allowance of the ``zone:cross`` row of ``rule_id`` for crossings outside the windows: 0, the
    rule allows none; ``None`` when the rule has no such row (the router then builds no crossing wall)."""
    return 0 if any(r.rule == rule_id and r.kind == "zone:cross" for r in I9_TERMS) else None


@dataclass(frozen=True, slots=True)
class TermLink:
    """One clock link, as the lint follows it: the clock entry's id and the link's nets from the source to
    the load (the load net last). A builder passes it with every term of a ``payer_unit="link"`` row."""

    clock: str
    nets: tuple[str, ...]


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
                for name in (row.band_fn, row.cost_fn, row.keys_fn):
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


def _key_groups(
    rule: Rule, row: TermRow, t: FieldSpec, mod: ModuleType | None, link: TermLink | None
) -> list[tuple[str, Sequence[InstanceKey]]]:
    """The instance keys the lint resolves this term's limits with: one group per (payer, source) pair, or
    one per clock link for a link row, each with a label for messages."""
    fn = cast(Callable[[str, str], Sequence[InstanceKey]], getattr(mod, row.keys_fn))
    if row.payer_unit == "link":
        return (
            [] if link is None or not link.nets else [(f"clocks/{link.clock}", fn(link.clock, link.nets[-1]))]
        )
    role = FIELD_PAYER.get(rule.id, PAYER_DEFAULT)
    out: list[tuple[str, Sequence[InstanceKey]]] = []
    for payer in t.nets:
        for src in t.source_nets:
            victim, aggressor = (src, payer) if role == "aggressor" else (payer, src)
            out.append((f"{victim}|{aggressor}", fn(victim, aggressor)))
    return out


def _check_field(
    rule: Rule,
    row: TermRow,
    t: FieldSpec,
    ctx: RuleContext | None,
    pitch_nm: int | None,
    f3: F3Fn | None,
    victims: Collection[str] | None,
    link: TermLink | None,
) -> list[str]:
    rid = rule.id
    out: list[str] = []
    if not row.band_fn:
        return [f"{rid}: {row.kind} builds no term ({row.limit_note})"]
    # Applicability: the term exists because nets are in scope, so both sides must resolve.
    if not t.nets or not t.source_nets:
        out.append(f"{rid}: field term needs at least one paying net and one source net")
    if t.source == "nets" and len(t.source_nets) > 1:
        out.append(f"{rid}: one field term per source net, the lint reports per pair")
    if len(set(t.nets)) != len(t.nets) or len(set(t.source_nets)) != len(t.source_nets):
        out.append(f"{rid}: field term lists a net twice")
    if set(t.nets) & set(t.source_nets):
        out.append(f"{rid}: a net both pays and sources the field")
    if not t.layers:
        out.append(f"{rid}: field term has no layer")
    if row.per_layer and len(t.layers) > 1:
        out.append(f"{rid}: the lint applies the allowance per layer, so one field term per layer")
    if t.source == "cells" and not row.area_sources:
        out.append(f"{rid}: the lint does not judge area copper, so it is no source")
    if t.axis_only != row.axis_only:
        out.append(f"{rid}: axis_only is {t.axis_only}, the row says {row.axis_only}")
    if t.w_payer_nm <= 0 or t.w_source_nm <= 0:
        out.append(f"{rid}: field term widths must be positive")
    if t.band_nm < 0 or t.allow_nm < 0 or t.den_nm < 1:
        out.append(f"{rid}: band and allowance must be >= 0 and the denominator >= 1")
    if pitch_nm is None:
        out.append(f"{rid}: the margin check needs the grid pitch")
    else:
        floor = margin_floor_nm(t.band_nm, pitch_nm)
        if t.margin_nm < floor:
            out.append(f"{rid}: margin {t.margin_nm} is below the floor {floor}")
    if row.payer_unit == "link":
        if link is None or not link.nets:
            out.append(f"{rid}: a link term needs the clock link it prices")
        elif set(t.nets) != set(link.nets):
            out.append(f"{rid}: the paying nets must be exactly the nets of clock link {link.clock!r}")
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
    band_fn = getattr(mod, row.band_fn)
    for label, keys in _key_groups(rule, row, t, mod, link):
        try:
            allow = int(mm_to_nm(float(ctx.limit_for(row.allow_param, rule.params, keys).value)))
            lint_band = int(band_fn(ctx, keys, t.w_payer_nm, t.w_source_nm))
        except (TypeError, ValueError) as exc:
            out.append(f"{rid}: cannot resolve the rule's limits for {label} ({exc})")
            continue
        if t.allow_nm != allow:
            name = row.allow_param
            out.append(f"{rid}: term allowance {t.allow_nm} is not the rule's {name} for {label} ({allow})")
        band = term_band_nm(row.band_form, lint_band, t.source, t.w_source_nm)
        if t.band_nm != band:
            out.append(f"{rid}: term band {t.band_nm} is not the rule's {row.band_fn} for {label} ({band})")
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
    link: TermLink | None = None,
) -> list[str]:
    """Problems of the terms one rule returned.

    Always: the term names the rule, its kind is a row, a net term's tier equals the rule's tier (a SOFT
    rule's term is never priced HARD) and its groups make sense; a field term has a band function in its row,
    a paying net and exactly one source net, one layer when its row is ``per_layer``, a link row's payers
    equal to ``link``'s nets, consistent flags and a margin at least ``margin_floor_nm`` (``pitch_nm`` is
    required for a field term). With ``f3``: the term's F3 agrees with the rule's ``_cost`` one millimetre
    over the allowance, within 1 LSB. With ``victims``: the payer side is the one ``FIELD_PAYER`` names.
    With ``ctx``: the weight is the rule's own (``round(ctx.weight * 65536)``, SOFT only); a field term's
    allowance and band equal the rule's ``allow_param`` and ``band_fn`` for every (payer, source) pair of
    the term, each resolved with the keys the rule's ``keys_fn`` gives for that pair (a builder splits a term
    whose pairs resolve differently); a path or net term's limit is the first limit parameter as the rule
    resolves it for ``keys``. ``ctx`` should carry the run's overrides (``check_rule_terms`` builds one).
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
            out.extend(_check_field(rule, row, t, ctx, pitch_nm, f3, victims, link))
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
