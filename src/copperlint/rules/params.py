"""Where a run's limits come from: board-level parameters, per-instance overrides, and how they are checked.

Order of precedence for the limit a rule compares against, highest first (``RuleContext.limit_for``):

1. instance: an approved per-instance value (intent section ``limits``, or a field of an approved entry
   that the table in ``_embedded`` maps onto one: a proximity rule's ``params``, a hot loop's ``params``,
   an anchor's ``tolerance_mm``, a matched group's ``max_skew_mm`` / ``max_length_mm``, a differential
   pair's ``max_skew_mm`` / ``max_uncoupled_mm``, a thermal pair's ``min_distance_mm``, a net class's
   ``max_ir_drop_mv`` / ``max_current_a``, a KiCad DRC exclusion);
2. board: ``rules.<RULE-ID>.params.<name>`` of an entry with ``status: approved``;
3. ruleset: ``RuleSet.param_overrides`` (the command line's ``--param RULE.name=value``);
4. fab: a value a rule passes as ``fallback`` from the fab profile;
5. default: the rule's declared default (``Param.default``).

The board's own approved intent therefore beats the command line. A bad value in the intent is listed as an
unknown and the next layer stays in force; a bad value in the ruleset raises ``ParamError``, because it is a
mistake of whoever started the run. A parameter declared with ``board=False`` exists only per instance.

Rules read a board-level value with ``ctx.param`` and an instance limit with ``ctx.limit_for``; the report
prints the layer (``limit_source``) and every override with its state (``overrides``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import product
from typing import Any, Final, Literal, cast

from copperlint.core.model import BoardStatic, Footprint
from copperlint.intent.approval import is_human
from copperlint.intent.evidence import stale_parts
from copperlint.rules.base import (
    InstanceKey,
    Layer,
    Limit,
    Origin,
    Override,
    OverrideIndex,
    Param,
    ParamValue,
    ResolvedParam,
    Rule,
    RuleContext,
    Unknown,
)
from copperlint.rules.tokens import resolve

__all__ = [
    "INTENT_KEY",
    "ChainItem",
    "InstanceKey",
    "Layer",
    "Limit",
    "Origin",
    "Override",
    "OverrideAnalysis",
    "OverrideIndex",
    "OverrideProblem",
    "ParamError",
    "ResolvedParam",
    "SELECTOR_KINDS",
    "analyse_overrides",
    "build_override_index",
    "check_value",
    "explain_chain",
    "group_key",
    "net_key",
    "pair_key",
    "parse_param_overrides",
    "part_key",
    "pin_key",
    "resolve_params",
    "selector_from_key",
    "selector_keys",
    "selector_kind",
    "validate_overrides",
    "with_overrides",
]

ParamOverrides = Mapping[str, Mapping[str, ParamValue]]
"""Rule id to parameter name to value."""

INTENT_KEY: Final = "rules"
DRC_SOURCE: Final = "kicad_drc_exclusion"
"""Provenance source of the entries derived from a KiCad project's DRC exclusions."""
_REAL_UNITS: Final = frozenset({"mm", "mm2", "ratio", "deg", "ps"})
"""Parameters in these units take fractions even when their default is a whole number."""
TOPO: Final = "PROX-DECAP-TOPO"
_PARAMS_SECTIONS: Final = frozenset({"proximity_rules", "hot_loops"})
"""Sections whose approved entries carry limits in a ``params`` mapping; the others carry them as fields."""

_FIELD_ROWS: Final = (
    # (section, entry field, rule, parameter, the key the entry's field is set on)
    ("matched_groups", "max_skew_mm", "TIMING-PROXY", "max_skew_mm", "group"),
    ("matched_groups", "max_length_mm", "TIMING-PROXY-MAX", "max_length_mm", "group"),
    ("matched_groups", "max_skew_mm", "TIMING-LEN", "max_skew_mm", "group"),
    ("matched_groups", "max_length_mm", "TIMING-LEN", "max_length_mm", "group"),
    ("matched_groups", "max_delay_skew_ps", "TIMING-DELAY", "max_delay_skew_ps", "group"),
    ("matched_groups", "max_delay_ps", "TIMING-DELAY", "max_delay_ps", "group"),
    ("diff_pairs", "max_skew_mm", "DIFF-COUPLE", "max_skew_mm", "group"),
    ("diff_pairs", "max_uncoupled_mm", "DIFF-COUPLE", "max_uncoupled_mm", "group"),
    ("thermal_pairs", "min_distance_mm", "THERM-SEP", "min_distance_mm", "pair"),
    ("net_classes", "max_ir_drop_mv", "NOISE-IR", "max_ir_drop_mv", "nets"),
    ("net_classes", "max_current_a", "CURRENT-WIDTH", "max_current_a", "nets"),
    ("filters", "max_distance_mm", "PROX-CRIT", "filter_max_distance_mm", "group"),
    ("symmetric_pairs", "max_length_diff_mm", "SYM-DIFF", "max_length_diff_mm", "group"),
    ("symmetric_pairs", "max_offset_mm", "SYM-PLACE", "max_offset_mm", "group"),
    ("guards", "min_clearance_mm", "HIZ-SPACE", "min_clearance_mm", "group"),
    ("guards", "max_gap_mm", "GUARD-RING", "max_gap_mm", "group"),
    ("guards", "guard_gap_mm", "GUARD-RING", "guard_gap_mm", "group"),
    ("guards", "style", "GUARD-RING", "style", "group"),
    ("guards", "reach_mm", "GUARD-RING", "reach_mm", "group"),
    ("guards", "fence_pitch_mm", "GUARD-RING", "fence_pitch_mm", "group"),
    ("guards", "reach_mm", "GUARD-VIA", "reach_mm", "group"),
    ("guards", "stitch_pitch_mm", "GUARD-VIA", "stitch_pitch_mm", "group"),
    ("guards", "max_unstitched_mm", "GUARD-VIA", "max_unstitched_mm", "group"),
    ("guards", "pad_reach_mm", "GUARD-VIA", "pad_reach_mm", "group"),
    ("guards", "max_under_mm", "HIZ-UNDER", "max_under_mm", "group"),
    ("sensor_chains", "max_uncoupled_mm", "SENSE-PAIR", "max_uncoupled_mm", "group"),
    ("sensor_chains", "max_skew_mm", "SENSE-PAIR", "max_skew_mm", "group"),
    ("sensor_chains", "max_vias", "SENSE-PAIR", "max_vias", "group"),
    ("sensor_chains", "exempt_pad_box", "SENSE-PAIR", "exempt_pad_box", "group"),
    ("regulators", "fb_max_length_mm", "PWR-FB-ROUTE", "max_length_mm", "group"),
    ("regulators", "fb_min_clearance_mm", "PWR-FB-ROUTE", "min_clearance_mm", "group"),
    ("regulators", "sw_min_clearance_mm", "PWR-SW-CLEAR", "min_clearance_mm", "group"),
    ("regulators", "shield_margin_mm", "PWR-SW-SHIELD", "margin_mm", "group"),
    ("regulators", "fb_max_tap_mm", "PWR-FB-ROUTE", "max_tap_distance_mm", "group"),
    ("regulators", "cin_order_tol_mm", "PWR-CIN-ORDER", "order_tol_mm", "group"),
    ("regulators", "fb_node_max_spread_mm", "PWR-FB-NODE", "max_spread_mm", "group"),
    ("regulators", "fb_node_max_copper_mm", "PWR-FB-NODE", "max_node_copper_mm", "group"),
    ("regulators", "fb_node_max_pour_mm2", "PWR-FB-NODE", "max_pour_mm2", "group"),
    ("power_stages", "gate_max_length_mm", "PWR-GATE-ROUTE", "max_length_mm", "group"),
    ("power_stages", "gate_max_vias", "PWR-GATE-ROUTE", "max_vias", "group"),
    ("power_stages", "gate_min_width_mm", "PWR-GATE-ROUTE", "min_width_mm", "group"),
    ("clocks", "max_length_mm", "MS-CLK-ADC", "max_length_mm", "group"),
    ("clocks", "max_vias", "MS-CLK-ADC", "max_vias", "group"),
    ("clocks", "min_gap_mm", "MS-CLK-ADC", "min_gap_mm", "group"),
    ("clocks", "max_skew_mm", "CLK-FANOUT", "max_skew_mm", "group"),
    ("analog_channels", "max_stage_mm", "MS-INPUT-CHAIN", "max_stage_mm", "group"),
    ("analog_channels", "max_filter_mm", "MS-INPUT-CHAIN", "max_filter_mm", "group"),
    ("analog_channels", "order_tol_mm", "MS-INPUT-CHAIN", "order_tol_mm", "group"),
    ("ac_couplings", "max_dist_mm", "ACNET-CHECK", "max_dist_mm", "group"),
    ("ac_couplings", "corner_ratio", "ACNET-CHECK", "corner_ratio", "group"),
    ("ldos", "max_cap_dist_mm", "PSU-AN-LDO", "max_cap_dist_mm", "group"),
    ("decap_requirements", "value_tolerance", "PDN-CAPSET", "value_tolerance", "group"),
    ("data_converters", "max_output_resistor_mm", "MS-OUT-DAMP", "max_dist_mm", "group"),
    ("references", "min_edge_mm", "REF-STRESS", "min_edge_mm", "group"),
    ("references", "max_edge_mm", "REF-STRESS", "max_edge_mm", "group"),
    ("references", "min_hole_mm", "REF-STRESS", "min_hole_mm", "group"),
    ("references", "min_connector_mm", "REF-STRESS", "min_connector_mm", "group"),
    ("references", "min_heat_mm", "REF-STRESS", "min_heat_mm", "group"),
)
"""Entry fields of the intent that are limits, and where each is read as an instance value. A matched group
keeps its length limit under TIMING-PROXY-MAX (the hard rule) and TIMING-LEN, its skew limit under the soft
TIMING-PROXY and TIMING-LEN."""
_MAX_CITATIONS: Final = 3
_MAX_EXPANSION: Final = 256


class ParamError(ValueError):
    """A parameter override names no rule or parameter, or its value is not valid."""


# --------------------------------------------------------------------------- instance keys


def part_key(fp: Footprint) -> InstanceKey:
    return InstanceKey("part", fp.key)


def pin_key(fp: Footprint, pad_index: int) -> InstanceKey:
    return InstanceKey("pin", f"{fp.key}#{fp.pads[pad_index].number}")


def net_key(name: str) -> InstanceKey:
    return InstanceKey("net", name)


def pair_key(a: InstanceKey, b: InstanceKey) -> InstanceKey:
    """Key of two parts or pins; order does not matter."""
    return InstanceKey("pair", "|".join(sorted([a.value, b.value])))


def group_key(entry_ref: str) -> InstanceKey:
    """Key of an intent entry, ``<section>/<id>`` (a hot loop, a matched group)."""
    return InstanceKey("group", entry_ref)


# --------------------------------------------------------------------------- value checks


def check_value(rule_id: str, name: str, param: Param, raw: object) -> ParamValue:
    """``raw`` as a value of ``param``; ``ParamError`` when it does not fit."""
    where = f"{rule_id}.{name}"
    if isinstance(param.default, bool):
        if not isinstance(raw, bool):
            raise ParamError(f"{where}: expected true or false, got {raw!r}")
        return raw
    if isinstance(param.default, str):
        if not isinstance(raw, str):
            raise ParamError(f"{where}: expected a string, got {raw!r}")
        if param.choices is not None and raw not in param.choices:
            raise ParamError(f"{where}: {raw!r} is not one of {', '.join(param.choices)}")
        return raw
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ParamError(f"{where}: expected a number, got {raw!r}")
    if isinstance(raw, float) and not math.isfinite(raw):
        raise ParamError(f"{where}: value must be finite")
    if param.minimum is not None and raw < param.minimum:
        raise ParamError(f"{where}: {raw!r} is below the minimum {param.minimum:g}")
    if param.maximum is not None and raw > param.maximum:
        raise ParamError(f"{where}: {raw!r} is above the maximum {param.maximum:g}")
    if isinstance(param.default, int) and param.unit not in _REAL_UNITS:
        if raw != int(raw):
            raise ParamError(f"{where}: expected a whole number, got {raw!r}")
        return int(raw)
    return raw


def parse_param_overrides(items: Sequence[str], rules: Sequence[Rule]) -> dict[str, dict[str, ParamValue]]:
    """Parse ``RULE-ID.name=value`` strings (the command line form) into an override table.

    Numbers are read for numeric parameters, the text as is for string parameters. A repeated
    parameter keeps its last value.
    """
    by_id = {r.id: r for r in rules}
    out: dict[str, dict[str, ParamValue]] = {}
    for item in items:
        left, eq, text = item.partition("=")
        rule_id, dot, name = left.partition(".")
        if not eq or not dot or not rule_id or not name:
            raise ParamError(f"bad parameter override {item!r}; expected RULE-ID.name=value")
        rule = by_id.get(rule_id)
        if rule is None:
            raise ParamError(f"{item!r}: unknown rule {rule_id!r}")
        param = rule.params.get(name)
        if param is None:
            raise ParamError(f"{item!r}: rule {rule_id} has no parameter {name!r}")
        if not param.board:
            raise ParamError(f"{item!r}: {rule_id}.{name} is set per instance, not for the whole board")
        raw: object = text
        if isinstance(param.default, bool):
            raw = {"true": True, "false": False}.get(text.lower(), text)
        elif not isinstance(param.default, str):
            try:
                raw = int(text) if text.lstrip("+-").isdigit() else float(text)
            except ValueError:
                raise ParamError(f"{item!r}: {text!r} is not a number") from None
        out.setdefault(rule_id, {})[name] = check_value(rule_id, name, param, raw)
    return out


def validate_overrides(overrides: ParamOverrides, rules: Sequence[Rule]) -> None:
    """Check a ruleset's override table against the rules it will run; raises ``ParamError``."""
    by_id = {r.id: r for r in rules}
    for rule_id in sorted(overrides):
        rule = by_id.get(rule_id)
        if rule is None:
            raise ParamError(f"parameter override for unknown rule {rule_id!r}")
        for name in sorted(overrides[rule_id]):
            param = rule.params.get(name)
            if param is None:
                raise ParamError(f"rule {rule_id} has no parameter {name!r}")
            if not param.board:
                raise ParamError(f"{rule_id}.{name} is set per instance, not for the whole board")
            check_value(rule_id, name, param, overrides[rule_id][name])


def overrides_tag(overrides: ParamOverrides) -> str:
    """A short stable text of an override table, for the state hash; empty when there are none."""
    parts = [f"{r}.{n}={overrides[r][n]!r}" for r in sorted(overrides) for n in sorted(overrides[r])]
    return ";".join(parts)


def _mapping(x: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", x) if isinstance(x, Mapping) else {}


def _list(x: object) -> list[Any]:
    return cast("list[Any]", x) if isinstance(x, list) else []


def _intent_params(intent: Mapping[str, Any], rule_id: str) -> Mapping[str, Any]:
    entry = _mapping(_mapping(intent.get(INTENT_KEY)).get(rule_id))
    if entry.get("status") != "approved":
        return {}
    return _mapping(entry.get("params"))


def resolve_params(
    rule: Rule, intent: Mapping[str, Any], overrides: ParamOverrides
) -> tuple[dict[str, ResolvedParam], list[Unknown]]:
    """The board-level value of every declared parameter of ``rule`` with its source, and the intent
    entries that could not be used (unknown name, wrong type, instance-only parameter), listed instead of
    applied. The approved intent beats the ruleset, which beats the default."""
    resolved: dict[str, ResolvedParam] = {
        name: ResolvedParam(p.default, p.source, "default") for name, p in rule.params.items()
    }
    issues: list[Unknown] = []
    for name, raw in sorted(overrides.get(rule.id, {}).items()):
        param = rule.params.get(name)
        if param is None:
            raise ParamError(f"rule {rule.id} has no parameter {name!r}")
        if not param.board:
            raise ParamError(f"{rule.id}.{name} is set per instance, not for the whole board")
        resolved[name] = ResolvedParam(
            check_value(rule.id, name, param, raw), f"ruleset override {rule.id}.{name}", "ruleset"
        )
    from_intent = _intent_params(intent, rule.id)
    prov = _mapping(_mapping(_mapping(intent.get(INTENT_KEY)).get(rule.id)).get("provenance")).get("source")
    via = f" ({prov})" if isinstance(prov, str) and prov else ""
    for name in sorted(from_intent):
        param = rule.params.get(name)
        if param is None:
            issues.append(Unknown("param", f"{rule.id}: intent sets unknown parameter {name!r}"))
            continue
        if not param.board:
            issues.append(
                Unknown("param", f"{rule.id}: {name!r} is an instance-only parameter; use a limits entry")
            )
            continue
        try:
            value = check_value(rule.id, name, param, from_intent[name])
        except ParamError as exc:
            issues.append(Unknown("param", f"intent override ignored: {exc}"))
            continue
        resolved[name] = ResolvedParam(
            value, f"intent rules.{rule.id}.params.{name}{via}", "board", f"{INTENT_KEY}/{rule.id}"
        )
    return resolved, issues


# --------------------------------------------------------------------------- selectors


def _pad_indices(fp: Footprint, text: str) -> tuple[int, ...]:
    """Pads a pin text names: every pad with that number, else every pad with that pin function."""
    by_number = tuple(i for i, p in enumerate(fp.pads) if p.number == text)
    if by_number:
        return by_number
    return tuple(i for i, p in enumerate(fp.pads) if p.pinfunction == text)


def _pin_keys(fp: Footprint, text: str) -> list[InstanceKey]:
    seen: dict[str, InstanceKey] = {}
    for i in _pad_indices(fp, text):
        if fp.pads[i].number:
            k = pin_key(fp, i)
            seen.setdefault(k.value, k)
    return list(seen.values())


@dataclass(frozen=True, slots=True)
class _Selected:
    keys: tuple[InstanceKey, ...] = ()
    error: str | None = None


def _token_keys(static: BoardStatic, intent: Mapping[str, Any], token: object) -> _Selected:
    """Keys of a component token (one part key) or a pin token (``tok.pad``: one key per pad number)."""
    if not isinstance(token, str) or not token:
        return _Selected(error="not a component or pin token")
    comp, dot, pin = token.partition(".")
    res = resolve(static, intent, comp)
    if res.row is None:
        return _Selected(error=f"{comp}: {res.note or 'names no component'}")
    fp = static.footprints[res.row]
    if not dot:
        return _Selected((part_key(fp),))
    keys = _pin_keys(fp, pin)
    if not keys:
        return _Selected(error=f"{comp} ({fp.ref}) has no pin {pin}")
    return _Selected(tuple(keys))


SELECTOR_KINDS: Final = ("part", "pin", "net", "pair", "group")


def selector_kind(on: object) -> str | None:
    """The one key kind an ``instanceSelector`` names, or ``None`` when it names none or several."""
    found = [k for k in SELECTOR_KINDS if k in _mapping(on)]
    return found[0] if len(found) == 1 else None


def _group_exists(intent: Mapping[str, Any], ref: str) -> bool:
    section, _, ident = ref.partition("/")
    return any(_mapping(e).get("id") == ident for e in _list(intent.get(section)))


def selector_keys(static: BoardStatic, intent: Mapping[str, Any], on: object) -> _Selected:
    """Instance keys an ``instanceSelector`` names, or why it names none."""
    sel = _mapping(on)
    found = [k for k in ("part", "pin", "net", "pair", "group") if k in sel]
    if len(found) != 1:
        return _Selected(error="a selector names exactly one of part, pin, net, pair, group")
    kind = found[0]
    value = sel[kind]
    if kind == "part":
        if "." in str(value):
            return _Selected(error=f"part selector {value!r} names a pin")
        return _token_keys(static, intent, value)
    if kind == "pin":
        if "." not in str(value):
            return _Selected(error=f"pin selector {value!r} needs <component>.<pad or function>")
        return _token_keys(static, intent, value)
    if kind == "net":
        if not isinstance(value, str) or value not in static.net_index:
            return _Selected(error=f"no net named {value!r}")
        return _Selected((net_key(value),))
    if kind == "group":
        if not isinstance(value, str) or not _group_exists(intent, value):
            return _Selected(error=f"no entry {value!r}")
        return _Selected((group_key(value),))
    items = _list(value)
    if len(items) != 2:
        return _Selected(error="a pair selector has exactly two items")
    sides = [_token_keys(static, intent, it) for it in items]
    for s in sides:
        if s.error is not None:
            return s
    combos = {pair_key(a, b) for a, b in product(sides[0].keys, sides[1].keys)}
    if len(combos) > _MAX_EXPANSION:
        return _Selected(error="the pair selector names too many pins")
    return _Selected(tuple(sorted(combos)))


def selector_from_key(key: str) -> dict[str, Any]:
    """The ``on`` selector that names the instance key text ``key`` (``InstanceKey.text()``): the inverse of
    ``selector_keys`` for a single key. A part key is ``{part: <id>}``, a pin key ``{pin: <id>.<pad>}``,
    a pair
    ``{pair: [<token>, <token>]}`` (each end a part or pin token)."""
    kind, _, value = key.partition(":")

    def token(text: str) -> str:
        comp, hash_, pad = text.rpartition("#")
        return f"{comp}.{pad}" if hash_ else text

    if kind == "part" and value and "#" not in value:
        return {"part": value}
    if kind == "pin" and "#" in value:
        return {"pin": token(value)}
    if kind in ("net", "group") and value:
        return {kind: value}
    if kind == "pair":
        ends = value.split("|")
        if len(ends) == 2 and all(ends):
            return {"pair": [token(e) for e in ends]}
    raise ParamError(f"{key!r} is not an instance key")


# --------------------------------------------------------------------------- candidates


@dataclass(frozen=True, slots=True)
class OverrideProblem:
    """Why a candidate override was not indexed. ``code`` is the linter's finding code."""

    entry: str
    path: str
    code: str
    detail: str


@dataclass(frozen=True, slots=True)
class _Cand:
    entry: str
    path: str
    rule: str
    param: str
    value: object
    selected: _Selected
    source: str
    cited: bool
    stale: tuple[str, ...]
    citations: tuple[tuple[str | None, int | None], ...]
    embedded: bool


def _source_of(entry: Mapping[str, Any]) -> str:
    prov = _mapping(entry.get("provenance"))
    for k in ("source", "by"):
        v = prov.get(k)
        if isinstance(v, str) and v:
            return v
    return "intent"


def _citations(entry: Mapping[str, Any]) -> tuple[tuple[str | None, int | None], ...]:
    out: list[tuple[str | None, int | None]] = []
    for c in _list(entry.get("citations"))[:_MAX_CITATIONS]:
        m = _mapping(c)
        doc = m.get("doc")
        page = m.get("page")
        out.append(
            (
                doc if isinstance(doc, str) else None,
                page if isinstance(page, int) and not isinstance(page, bool) else None,
            )
        )
    return tuple(out)


def _entry_ref(section: str, entry: Mapping[str, Any]) -> str:
    prov = _mapping(entry.get("provenance"))
    ref = entry.get("ref")
    if section == "limits" and prov.get("source") == DRC_SOURCE and isinstance(ref, str) and ref:
        return ref  # derived from the KiCad project: kicad/drc_exclusion#<n>
    return f"{section}/{entry.get('id')}"


def _limit_cands(static: BoardStatic, intent: Mapping[str, Any], statuses: Sequence[str]) -> list[_Cand]:
    out: list[_Cand] = []
    for i, raw in enumerate(_list(intent.get("limits"))):
        e = _mapping(raw)
        if not e or e.get("status") not in statuses:
            continue
        if e.get("param") == "allow":  # an allowance, not a limit: ``rules.allowance`` reads it
            continue
        if (
            e.get("param") == "required"
            and e.get("status") == "approved"
            and not is_human(str(_mapping(e.get("provenance")).get("approved_by", "")))
        ):
            continue  # a required HARD case is a person's decision
        out.append(
            _Cand(
                _entry_ref("limits", e),
                f"limits[{i}]",
                str(e.get("rule", "")),
                str(e.get("param", "")),
                e.get("value"),
                selector_keys(static, intent, e.get("on")),
                _source_of(e),
                bool(_list(e.get("citations"))),
                tuple(stale_parts(e, static)),
                _citations(e),
                False,
            )
        )
    return out


def _pad_by_token(fp: Footprint, token: str) -> int | None:
    """Pad index of an intent pin token: the pad number first, else the pin function. Lowest index wins."""
    idx = _pad_indices(fp, token)
    return idx[0] if idx else None


def _embedded_cands(
    static: BoardStatic, intent: Mapping[str, Any], decls: Mapping[str, Mapping[str, Param]]
) -> list[_Cand]:
    """Per-entry fields of approved entries read as instance values (the embedded-limits table).

    A field whose parameter takes no instance keys is skipped: the rule that owns it still reads the
    entry itself. Rows whose component or target does not resolve are skipped too; the rule reports that.
    """
    out: list[_Cand] = []

    def add(
        section: str,
        i: int,
        e: Mapping[str, Any],
        rule: str,
        name: str,
        value: object,
        keys: tuple[InstanceKey, ...],
        field: str | None = None,
    ) -> None:
        out.append(
            _Cand(
                f"{section}/{e.get('id')}",
                f"{section}[{i}].params.{name}"
                if section in _PARAMS_SECTIONS
                else f"{section}[{i}].{field or name}",
                rule,
                name,
                value,
                _Selected(keys),
                _source_of(e),
                bool(_list(e.get("citations"))),
                tuple(stale_parts(e, static)),
                _citations(e),
                True,
            )
        )

    def takes_keys(rule: str, name: str) -> bool:
        p = decls.get(rule, {}).get(name)
        return p is not None and bool(p.keys)

    for i, raw in enumerate(_list(intent.get("proximity_rules"))):
        e = _mapping(raw)
        rule = str(e.get("rule", ""))
        if e.get("status") != "approved" or not (rule in decls or (rule == "PROX-DECAP" and TOPO in decls)):
            continue
        params = _mapping(e.get("params"))
        names = [n for n in sorted(params) if takes_keys(rule, n)]
        # a decoupling entry may bound the loop its pair is checked with (PROX-DECAP-TOPO reads it)
        topo = [
            n
            for n in sorted(params)
            if rule == "PROX-DECAP" and not takes_keys(rule, n) and takes_keys(TOPO, n)
        ]
        if not names and not topo:
            continue
        comp = resolve(static, intent, str(e.get("component", ""))).row
        if comp is None:
            continue
        key = part_key(static.footprints[comp])
        target = _mapping(e.get("target"))
        if target:
            t_row = resolve(static, intent, str(target.get("ref", ""))).row
            if t_row is None:
                continue
            t_fp = static.footprints[t_row]
            t_key = part_key(t_fp)
            if target.get("pin") is not None:
                pad = _pad_by_token(t_fp, str(target["pin"]))
                if pad is None or not t_fp.pads[pad].number:
                    continue
                t_key = pin_key(t_fp, pad)
            key = pair_key(key, t_key)
        for n in names:
            add("proximity_rules", i, e, rule, n, params[n], (key,))
        for n in topo:
            add("proximity_rules", i, e, TOPO, n, params[n], (key,))
    for i, raw in enumerate(_list(intent.get("hot_loops"))):
        e = _mapping(raw)
        if e.get("status") != "approved":
            continue
        params = _mapping(e.get("params"))
        for n in sorted(params):
            for loop_rule in ("LOOP-AREA", "PWR-LOOP-VIA", "PWR-LOOP-IMAGE"):
                if loop_rule in decls and takes_keys(loop_rule, n):
                    add("hot_loops", i, e, loop_rule, n, params[n], (group_key(f"hot_loops/{e.get('id')}"),))
    for i, raw in enumerate(_list(intent.get("anchors"))):
        e = _mapping(raw)
        if (
            e.get("status") != "approved"
            or "tolerance_mm" not in e
            or not takes_keys("HARD-ANCHOR", "tolerance_mm")
        ):
            continue
        row = resolve(static, intent, str(e.get("component", ""))).row
        if row is None:
            continue
        add(
            "anchors",
            i,
            e,
            "HARD-ANCHOR",
            "tolerance_mm",
            e["tolerance_mm"],
            (part_key(static.footprints[row]),),
        )
    for section, field, rule, name, kind in _FIELD_ROWS:
        if rule not in decls or not takes_keys(rule, name):
            continue
        for i, raw in enumerate(_list(intent.get(section))):
            e = _mapping(raw)
            if e.get("status") != "approved" or field not in e:
                continue
            keys = _field_keys(static, intent, e, section, kind)
            if keys:
                add(section, i, e, rule, name, e[field], keys, field)
    return out


def _field_keys(
    static: BoardStatic, intent: Mapping[str, Any], e: Mapping[str, Any], section: str, kind: str
) -> tuple[InstanceKey, ...]:
    """The keys an entry's own limit field is set on; none when the entry does not resolve (the rule that
    reads the entry reports that)."""
    if kind == "group":
        return (group_key(f"{section}/{e.get('id')}"),)
    if kind == "nets":
        names = {str(n) for n in _list(e.get("nets"))}
        return tuple(net_key(n) for n in sorted(names) if n in static.net_index)
    src = resolve(static, intent, str(e.get("source", ""))).row
    snd = resolve(static, intent, str(e.get("sensitive", ""))).row
    if src is None or snd is None or src == snd:
        return ()
    return (pair_key(part_key(static.footprints[src]), part_key(static.footprints[snd])),)


# --------------------------------------------------------------------------- the index


@dataclass(frozen=True, slots=True)
class OverrideAnalysis:
    index: OverrideIndex
    problems: tuple[OverrideProblem, ...] = ()


def _analyse(
    static: BoardStatic,
    intent: Mapping[str, Any],
    decls: Mapping[str, Mapping[str, Param]],
    statuses: Sequence[str],
) -> OverrideAnalysis:
    cands = _limit_cands(static, intent, statuses) + _embedded_cands(static, intent, decls)
    problems: list[OverrideProblem] = []
    issues: list[Unknown] = []
    good: list[Override] = []
    inactive: list[Override] = []

    def invalid(c: _Cand, code: str, detail: str) -> None:
        problems.append(OverrideProblem(c.entry, c.path, code, detail))
        issues.append(Unknown("override_invalid", f"{c.entry}: {detail}"))

    for c in cands:
        if c.selected.error is not None:
            invalid(c, "override-unresolved", c.selected.error)
            continue
        rule = decls.get(c.rule)
        if rule is None:
            for k in c.selected.keys:
                inactive.append(
                    Override(
                        c.rule,
                        c.param,
                        k,
                        cast("ParamValue", c.value),
                        c.entry,
                        c.source,
                        c.cited,
                        False,
                        c.citations,
                    )
                )
            issues.append(
                Unknown(
                    "override_inactive", f"{c.entry}: rule {c.rule!r} is not implemented; value not applied"
                )
            )
            continue
        param = rule.get(c.param)
        if param is None:
            invalid(c, "unknown-param", f"{c.rule} has no parameter {c.param!r}")
            continue
        bad_kind = sorted({k.kind for k in c.selected.keys if k.kind not in param.keys})
        if not param.keys or bad_kind:
            accepted = ", ".join(sorted(param.keys)) or "none"
            what = ", ".join(bad_kind) if bad_kind else "any"
            invalid(
                c, "override-bad-key", f"{c.rule}.{c.param} takes no {what} selector (it takes: {accepted})"
            )
            continue
        try:
            value = check_value(c.rule, c.param, param, c.value)
        except ParamError as exc:
            invalid(c, "bad-param-value", str(exc))
            continue
        if c.stale:
            problems.append(
                OverrideProblem(c.entry, c.path, "entry-stale", f"bound part changed: {', '.join(c.stale)}")
            )
            issues.append(
                Unknown(
                    "override_stale",
                    f"{c.entry}: bound part changed ({', '.join(c.stale)}); value not applied",
                    ids=c.stale,
                )
            )
        for k in c.selected.keys:
            good.append(
                Override(c.rule, c.param, k, value, c.entry, c.source, c.cited, bool(c.stale), c.citations)
            )
    unique = {o.row_id(): o for o in good}
    rows = tuple(sorted(unique.values(), key=lambda o: o.row_id()))
    table_lists: dict[tuple[str, str, InstanceKey], list[Override]] = {}
    for o in rows:
        table_lists.setdefault((o.rule, o.param, o.key), []).append(o)
    table: dict[tuple[str, str, InstanceKey], tuple[Override, ...]] = {}
    for tk in sorted(table_lists, key=lambda t: (t[0], t[1], t[2].text())):
        group = tuple(sorted(table_lists[tk], key=lambda o: o.entry))
        table[tk] = group
        live = [o for o in group if not o.stale]
        if len({repr(o.value) for o in live}) > 1:
            names = ", ".join(f"{o.entry}={o.value}" for o in live)
            detail = f"{tk[0]}.{tk[1]} on {tk[2].text()} has different approved values: {names}"
            issues.append(Unknown("override_conflict", detail))
            problems.append(OverrideProblem(live[0].entry, "", "override-conflict", detail))
    inactive_rows = tuple(sorted({o.row_id(): o for o in inactive}.values(), key=lambda o: o.row_id()))
    return OverrideAnalysis(
        OverrideIndex(table, rows, tuple(issues), inactive_rows),
        tuple(sorted(problems, key=lambda p: (p.entry, p.path, p.code, p.detail))),
    )


def analyse_overrides(
    static: BoardStatic,
    intent: Mapping[str, Any],
    rules: Sequence[Rule],
    *,
    statuses: Sequence[str] = ("approved",),
) -> OverrideAnalysis:
    """The override index plus the per-entry problems (for the linter). ``statuses`` widens which
    ``limits`` entries are checked (the linter looks at proposed ones too); embedded fields and the
    index itself only ever use approved entries."""
    return _analyse(static, intent, {r.id: r.params for r in rules}, statuses)


def build_override_index(
    static: BoardStatic, intent: Mapping[str, Any], rules: Sequence[Rule]
) -> OverrideIndex:
    """Every approved per-instance value of the intent, checked against the rules' declared parameters.

    Rows are sorted by ``(entry, rule, param, key)``; entries that cannot be used are listed in
    ``issues`` and not indexed. The lint and the placer's objective call this with the same arguments.
    """
    return analyse_overrides(static, intent, rules).index


def with_overrides(
    ctx: RuleContext, static: BoardStatic, intent: Mapping[str, Any], declared: Mapping[str, Param]
) -> RuleContext:
    """``ctx`` itself when the caller gave it an index, else a view of it with the index of this rule built
    from ``intent`` (rules called directly, as in tests). The view shares the collectors of ``ctx``."""
    if ctx.overrides is not None:
        return ctx
    analysis = _analyse(static, intent, {ctx.rule_id: declared}, ("approved",))
    ctx.unknowns.extend(analysis.index.issues)
    return replace(ctx, overrides=analysis.index)


# --------------------------------------------------------------------------- explanation


@dataclass(frozen=True, slots=True)
class ChainItem:
    """One layer a limit could have come from, and whether it was used or shadowed."""

    layer: Layer
    value: ParamValue
    state: Literal["used", "shadowed"]
    entry: str | None = None
    key: InstanceKey | None = None


def explain_chain(
    rule: Rule,
    param: str,
    keys: Sequence[InstanceKey],
    index: OverrideIndex,
    board: Mapping[str, ResolvedParam],
) -> list[ChainItem]:
    """Every approved instance value that matches ``keys`` and every lower layer, strongest first, with the
    one ``limit_for`` returns marked ``used``. Stale entries are not listed."""
    ctx = RuleContext(rule.id, 0.0, {}, overrides=index, board_params=board)
    won = ctx.limit_for(param, rule.params, keys)
    out: list[ChainItem] = []
    for k in keys:
        for ov in index.table.get((rule.id, param, k), ()):
            if ov.stale:
                continue
            state: Literal["used", "shadowed"] = (
                "used"
                if won.layer == "instance" and ov.entry == won.entry and ov.key == won.key
                else "shadowed"
            )
            out.append(ChainItem("instance", ov.value, state, ov.entry, ov.key))
    resolved = board.get(param)
    if resolved is not None and resolved.origin != "default":
        out.append(
            ChainItem(
                resolved.origin,
                resolved.value,
                "used" if won.layer == resolved.origin else "shadowed",
                resolved.entry,
            )
        )
    default = rule.params[param].default
    out.append(ChainItem("default", default, "used" if won.layer == "default" else "shadowed"))
    return out


def baseline_without(
    rule: Rule,
    param: str,
    keys: Sequence[InstanceKey],
    index: OverrideIndex,
    board: Mapping[str, ResolvedParam],
    entry: str,
) -> Limit:
    """The limit ``limit_for`` would return if the intent entry ``entry`` did not exist: the value a citation
    must beat. Other instance entries, the board layer, the fab fallback and the default still count."""
    table = {k: tuple(o for o in v if o.entry != entry) for k, v in index.table.items()}
    trimmed = replace(index, table={k: v for k, v in table.items() if v})
    ctx = RuleContext(rule.id, 0.0, {}, overrides=trimmed, board_params=board)
    return ctx.limit_for(param, rule.params, keys)
