"""Lint engine: runs rules, scores them, and assembles the deterministic report."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal

from copperlint.copper import CopperModel
from copperlint.core.model import (
    BoardStatic,
    Placement,
    Routing,
    attestations_hash,
    fab_hash,
    intent_hash,
    routing_hash,
    state_hash,
    static_hash,
)
from copperlint.core.units import mm_to_nm, nm_to_mm, round_cost
from copperlint.intent.entries import without_rejected
from copperlint.intent.lint import CheckContext, attestation_state
from copperlint.rules.allowance import allowance_specs, match_keys, resolve_allowances
from copperlint.rules.base import (
    CountingRule,
    Limit,
    Override,
    OverrideIndex,
    ParamValue,
    Priority,
    RequiringRule,
    ResolvedParam,
    Rule,
    RuleContext,
    SimItem,
    SimulationRule,
    Unknown,
    Violation,
)
from copperlint.rules.builtin._signal import record_issues
from copperlint.rules.params import build_override_index, resolve_params
from copperlint.rules.registry import CatalogEntry, RuleSet, coverage
from copperlint.rules.report import (
    TOP_K,
    DuplicateViolationId,
    Report,
    body_hash,
    convert_measure,
    make_envelope,
    page,
    score_key,
    sim_id,
    sort_key,
    violation_id,
)
from copperlint.rules.weights import OFF, resolve_priority, rule_weight

__all__ = [
    "ActiveRule",
    "Score",
    "active_rules",
    "available_inputs",
    "body_hash",
    "lint",
    "lint_body",
    "page",
    "rule_context",
    "score_key",
    "score_violations",
]


@dataclass(frozen=True, slots=True)
class Score:
    """Unrounded score key parts: HARD count, summed HARD magnitude (nm) and weighted soft cost."""

    hard_count: int
    hard_magnitude: int
    soft: float


def score_violations(runs: Mapping[str, Sequence[Violation]], weights: Mapping[str, float]) -> Score:
    """Full evaluation of the score from violations; ``weights`` maps SOFT rule ids to their weight."""
    count = 0
    magnitude = 0
    terms: list[float] = []
    for rule_id in sorted(runs):
        for v in runs[rule_id]:
            if v.magnitude is not None:
                count += 1
                magnitude += v.magnitude
            elif v.cost is not None:
                terms.append(weights[rule_id] * v.cost)
    return Score(count, magnitude, math.fsum(terms))


def available_inputs(routing: Routing) -> frozenset[str]:
    """Routing inputs on the board (``tracks``, ``vias``, ``zones``); a rule needs a subset of them."""
    have: set[str] = set()
    if routing.tracks or routing.arcs:
        have.add("tracks")
    if routing.vias:
        have.add("vias")
    if routing.zones:
        have.add("zones")
    return frozenset(have)


RuleStatus = Literal["ran", "skipped", "not_applicable"]


@dataclass(frozen=True, slots=True)
class ActiveRule:
    """One rule as a run sees it: the rule, its priority and weight, whether it runs, and its parameters.

    ``priority`` and ``weight`` are ``None`` / 0 for HARD rules and for rules the intent turns off.
    ``reason`` says why a rule is ``not_applicable``. ``params`` holds the value of every declared
    parameter with its source; ``issues`` lists intent parameter entries that were not used.
    """

    rule: Rule
    priority: Priority | None
    weight: float
    status: RuleStatus
    reason: str | None = None
    params: Mapping[str, ResolvedParam] = field(default_factory=lambda: {})
    issues: tuple[Unknown, ...] = ()
    run_params: Mapping[str, Mapping[str, ParamValue]] = field(default_factory=lambda: {})
    """The parameter values of every rule of the ruleset, by rule id (shared by the run's rules)."""


def active_rules(ruleset: RuleSet, intent_doc: Mapping[str, Any], routing: Routing) -> tuple[ActiveRule, ...]:
    """Which rules a run uses and with what weight and parameters, sorted by rule id.

    ``lint_body`` and the placer's objective both call this, so they filter and weight alike.
    Raises ``ParamError`` for a bad ruleset parameter override.
    """
    available = available_inputs(routing)
    out: list[ActiveRule] = []
    run: dict[str, Mapping[str, ParamValue]] = {}
    for rule in ruleset.rules:
        params, issues = resolve_params(rule, intent_doc, ruleset.param_overrides)
        run[rule.id] = {name: p.value for name, p in params.items()}
        priority = resolve_priority(rule, intent_doc)
        if priority == OFF:
            out.append(
                ActiveRule(rule, None, 0.0, "skipped", "turned off by the intent", params, tuple(issues), run)
            )
            continue
        assert priority is None or isinstance(priority, Priority)
        weight = 0.0
        if priority is not None:
            weight = rule_weight(priority, ruleset.unit_scale.get(rule.id), ruleset.priority_weights)
        missing = sorted(rule.needs - available)
        if missing:
            out.append(
                ActiveRule(
                    rule,
                    priority,
                    weight,
                    "not_applicable",
                    f"needs {', '.join(missing)}",
                    params,
                    tuple(issues),
                    run,
                )
            )
            continue
        out.append(ActiveRule(rule, priority, weight, "ran", None, params, tuple(issues), run))
    return tuple(sorted(out, key=lambda a: a.rule.id))


def rule_context(
    active: ActiveRule,
    fab_doc: Mapping[str, Any],
    facts: Mapping[str, Any] | None = None,
    *,
    fab_applied: dict[str, dict[str, Any]] | None = None,
    unknowns: list[Unknown] | None = None,
    overrides: OverrideIndex | None = None,
    used: set[tuple[str, str, str, str]] | None = None,
    matched: set[tuple[str, str, str, str]] | None = None,
) -> RuleContext:
    """The context a run gives ``active.rule``: weight, resolved parameters, fab values, facts and the
    per-instance override index. ``used`` and ``matched`` collect which overrides were looked up."""
    values: dict[str, ParamValue] = {name: p.value for name, p in active.params.items()}
    return RuleContext(
        active.rule.id,
        active.weight,
        fab_doc,
        fab_applied if fab_applied is not None else {},
        unknowns if unknowns is not None else [],
        dict(facts or {}),
        values,
        overrides=overrides,
        board_params=dict(active.params),
        run_params=active.run_params,
        used=used if used is not None else set(),
        matched=matched if matched is not None else set(),
    )


def _manual_items(
    catalog: Sequence[CatalogEntry],
    intent_doc: Mapping[str, Any],
    current_state: str,
    static: BoardStatic,
    placement: Placement,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Manual rows with their attestation state. A full-board attestation is current while its state hash
    equals the board's; a scoped one while its scope hash (named components and nets) is unchanged."""
    ctx = CheckContext(static=static, placement=placement, state_hash=current_state)
    latest: dict[str, tuple[datetime, int, Mapping[str, Any]]] = {}
    for index, att in enumerate(intent_doc.get("attestations") or []):
        at = datetime.fromisoformat(str(att["at"]))
        at = at if at.tzinfo else at.replace(tzinfo=UTC)
        item = str(att["item"])
        if item not in latest or (at, index) > latest[item][:2]:
            latest[item] = (at, index, att)
    items: list[dict[str, Any]] = []
    counts = {"unattested": 0, "attested": 0, "stale": 0, "failed": 0}
    for entry in sorted(catalog, key=lambda e: e.id):
        if entry.tier != "MANUAL":
            continue
        out: dict[str, Any] = {"item": entry.id, "tier": "MANUAL", "title": entry.title}
        if entry.how_to_check:
            out["how_to_check"] = entry.how_to_check
        if entry.id in latest:
            att = latest[entry.id][2]
            current = attestation_state(att, intent_doc, ctx)[0] == "current"
            out["state"] = "attested" if current else "stale"
            out["attestation"] = {
                k: att[k] for k in ("by", "at", "state_hash", "verdict", "note") if k in att
            }
            if current and att["verdict"] == "fail":
                counts["failed"] += 1
        else:
            out["state"] = "unattested"
        counts[out["state"]] += 1
        items.append(out)
    return items, counts


def lint_body(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent_doc: Mapping[str, Any],
    fab_doc: Mapping[str, Any],
    ruleset: RuleSet,
    *,
    facts: Mapping[str, Any] | None = None,
    external: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The deterministic part of the report: same inputs, same bytes.

    ``facts`` must be derived deterministically from the other inputs (no hash of its own).
    ``external`` holds imported violations (report-shaped dicts with their own ids, e.g. from a DRC run);
    they are sorted, id-checked, counted in ``by_rule`` and scored like native ones. Their ``cost`` is
    taken as already weighted. They are not part of the state hash: the caller derives them from the
    same board file.
    """
    intent_doc = without_rejected(intent_doc)
    inputs = {
        "static_hash": static_hash(static),
        "routing_hash": routing_hash(routing),
        "intent_hash": intent_hash(intent_doc),
        "fab_hash": fab_hash(fab_doc),
        "attestations_hash": attestations_hash(intent_doc),
    }
    state = state_hash(
        inputs["static_hash"],
        placement,
        inputs["intent_hash"],
        inputs["fab_hash"],
        ruleset.state_version,
        inputs["routing_hash"],
    )
    fab_applied: dict[str, dict[str, Any]] = {}
    unknowns: list[Unknown] = []
    rule_entries: dict[str, dict[str, Any]] = {}
    found: dict[str, list[Violation]] = {}
    counts: dict[str, tuple[int, int]] = {}
    weights: dict[str, float] = {}
    priorities: dict[str, Priority | None] = {}

    copper = CopperModel(static, placement, routing)
    index = build_override_index(static, intent_doc, ruleset.rules)
    unknowns.extend(index.issues)
    used: set[tuple[str, str, str, str]] = set()
    matched: set[tuple[str, str, str, str]] = set()
    ran: set[str] = set()
    limit_units = {r.id: {n: p.unit for n, p in r.params.items()} for r in ruleset.rules}
    allowances = resolve_allowances(static, intent_doc, allowance_specs(ruleset.catalog))
    unknowns.extend(allowances.issues)
    unknowns.extend(record_issues(static, intent_doc))
    allowed: list[dict[str, Any]] = []
    sims: list[SimItem] = []
    for act in active_rules(ruleset, intent_doc, routing):
        rule = act.rule
        entry: dict[str, Any] = {"version": rule.version, "tier": rule.tier}
        if rule.needs:
            entry["needs"] = sorted(rule.needs)
        entry["params"] = {name: _param_entry(p) for name, p in sorted(act.params.items())}
        rule_entries[rule.id] = entry
        unknowns.extend(act.issues)
        if act.status == "skipped":
            entry["status"] = "skipped"
            continue
        if act.priority is not None:
            entry["priority"] = act.priority.value
            entry["weight"] = act.weight
            weights[rule.id] = act.weight
        priorities[rule.id] = act.priority
        if act.status == "not_applicable":
            entry["status"] = "not_applicable"
            entry["reason"] = act.reason
            continue
        ctx = rule_context(
            act,
            fab_doc,
            facts,
            fab_applied=fab_applied,
            unknowns=unknowns,
            overrides=index,
            used=used,
            matched=matched,
        )
        ctx.copper = copper
        vs = _checked(rule, rule.violations(static, placement, routing, intent_doc, ctx))
        if ctx.not_applicable_reason is not None:
            entry["status"] = "not_applicable"
            entry["reason"] = ctx.not_applicable_reason
            continue
        entry["status"] = "ran"
        ran.add(rule.id)
        if rule.tier == "HARD":
            vs, passed = allowances.split(vs)
            allowed.extend(passed)
            if isinstance(rule, RequiringRule):
                scratch = replace(ctx, unknowns=[], fab_applied=dict(fab_applied))
                for v, ref, cited in rule.required_instances(static, placement, routing, intent_doc, scratch):
                    allowed.append(
                        {
                            "id": violation_id(v.rule, v.ids, v.discriminator),
                            "rule": v.rule,
                            "refs": list(v.refs),
                            "ids": list(v.ids),
                            "key": match_keys(v)[0],
                            "basis": "datasheet",
                            "entry": ref,
                            "cited": cited,
                        }
                    )
        found[rule.id] = vs
        if isinstance(rule, CountingRule):
            scratch = replace(
                ctx, unknowns=[], fab_applied=dict(fab_applied)
            )  # counting must not report twice
            counts[rule.id] = _checked_counts(
                rule, rule.instance_counts(static, placement, routing, intent_doc, scratch, vs)
            )
        if isinstance(rule, SimulationRule):
            scratch = replace(ctx, unknowns=[], fab_applied=dict(fab_applied))
            sims.extend(rule.needs_simulation(static, placement, routing, intent_doc, scratch))

    items: list[dict[str, Any]] = []
    by_rule: dict[str, dict[str, Any]] = {}
    for rule in ruleset.rules:
        vs = found.get(rule.id)
        if vs is None:
            continue
        rows = [
            _violation_dict(rule, v, priorities[rule.id], weights.get(rule.id, 0.0), static.origin)
            for v in vs
        ]
        items.extend(rows)
        if rule.tier == "HARD":
            by_rule[rule.id] = {"count": len(vs), "magnitude": nm_to_mm(sum(v.magnitude or 0 for v in vs))}
        else:
            terms = [weights[rule.id] * (v.cost or 0.0) for v in vs]
            by_rule[rule.id] = {"count": len(vs), "cost": round_cost(math.fsum(terms))}
        if rule.id in counts:
            by_rule[rule.id]["instances_checked"], by_rule[rule.id]["instances_fired"] = counts[rule.id]
    ext_rows, ext_allowed = allowances.split_drc(external)
    allowed = sorted([*allowed, *ext_allowed], key=lambda a: str(a["id"]))
    ext_count = 0
    ext_magnitude = 0
    ext_terms: list[float] = []
    ext_by_rule: dict[str, dict[str, Any]] = {}
    for row in ext_rows:
        slot = ext_by_rule.setdefault(str(row["rule"]), {"count": 0, "mag": 0, "terms": []})
        slot["count"] += 1
        if row["tier"] == "HARD":
            nm = mm_to_nm(row["magnitude_mm"])
            slot["mag"] += nm
            ext_count += 1
            ext_magnitude += nm
        else:
            slot["terms"].append(float(row["cost"]))
            ext_terms.append(float(row["cost"]))
    for rule_id in sorted(ext_by_rule):
        if rule_id in by_rule:
            raise ValueError(f"external violations use the id of a native rule: {rule_id}")
        slot = ext_by_rule[rule_id]
        if slot["terms"]:
            by_rule[rule_id] = {"count": slot["count"], "cost": round_cost(math.fsum(slot["terms"]))}
        else:
            by_rule[rule_id] = {"count": slot["count"], "magnitude": nm_to_mm(slot["mag"])}
    items.extend(ext_rows)
    items.sort(key=sort_key)
    seen: set[str] = set()
    for row in items:
        if row["id"] in seen:
            raise DuplicateViolationId(f"duplicate violation id {row['id']}; fix the rule's discriminator")
        seen.add(row["id"])

    for a in allowed:
        if a["id"] in seen:
            raise DuplicateViolationId(f"duplicate violation id {a['id']}; fix the rule's discriminator")
        seen.add(a["id"])

    native = score_violations(found, weights)
    score = Score(
        native.hard_count + ext_count,
        native.hard_magnitude + ext_magnitude,
        math.fsum([native.soft, *ext_terms]),
    )
    manual, manual_counts = _manual_items(ruleset.catalog, intent_doc, state, static, placement)
    override_rows, override_counts = _override_rows(index, ran, used, matched, limit_units)
    summary: dict[str, Any] = {
        "hard": score.hard_count,
        "hard_magnitude": nm_to_mm(score.hard_magnitude),
        "soft_cost": round_cost(score.soft),
        "by_rule": by_rule,
        "excluded_nets": sorted(n.name for n in static.nets if n.plane_net),
        "unknowns": [_unknown_dict(u) for u in sorted(unknowns, key=_unknown_key)],
        "coverage": coverage(ruleset.catalog),
        "manual": manual_counts,
        "overrides": override_counts,
        "top": [row["id"] for row in items[:TOP_K]],
    }
    if allowed:
        summary["allowed"] = len(allowed)
    body: dict[str, Any] = {
        "state_hash": state,
        "inputs": inputs,
        "ruleset": {
            "version": ruleset.version,
            "priority_profile": ruleset.profile,
            "priority_weights": dict(ruleset.priority_weights),
            "rules": rule_entries,
        },
        "fab_applied": {k: fab_applied[k] for k in sorted(fab_applied)},
        "summary": summary,
        "page": {"offset": 0, "limit": len(items), "total": len(items), "next_offset": None},
        "violations": items,
        "overrides": override_rows,
        "manual": manual,
    }
    if allowed:
        body["allowed"] = allowed
    if sims:
        body["needs_sim"] = _needs_sim_rows(sims, static.origin)
    return body


def _needs_sim_rows(items: Sequence[SimItem], origin: tuple[int, int]) -> list[dict[str, Any]]:
    """Report rows of the needs-simulation items (mm at the report's I/O), sorted by (rule, victim,
    aggressor, layers, id). Information only: they enter no cost, count or score."""
    rows: list[tuple[tuple[str, str, str, tuple[str, ...], str], dict[str, Any]]] = []
    for it in items:
        sid = sim_id(it.rule, it.discriminator)
        row: dict[str, Any] = {
            "id": sid,
            "rule": it.rule,
            "victim": it.victim,
            "aggressor": it.aggressor,
        }
        if it.link is not None:
            row["link"] = it.link
        row.update(
            {
                "layers": list(it.layers),
                "coupled_mm": nm_to_mm(it.coupled),
                "allow_mm": nm_to_mm(it.allow),
                "gap_mm": nm_to_mm(it.gap),
                "widths_mm": [nm_to_mm(it.widths[0]), nm_to_mm(it.widths[1])],
                "at_mm": [nm_to_mm(it.at[0] + origin[0]), nm_to_mm(it.at[1] + origin[1])],
                "reasons": list(it.reasons),
            }
        )
        if it.records:
            row["records"] = list(it.records)
        rows.append(((it.rule, it.victim, it.aggressor, it.layers, sid), row))
    rows.sort(key=lambda t: t[0])
    seen: set[str] = set()
    for key, _ in rows:
        if key[4] in seen:
            raise DuplicateViolationId(f"duplicate needs-simulation id {key[4]}; fix the discriminator")
        seen.add(key[4])
    return [r for _, r in rows]


def lint(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent_doc: Mapping[str, Any],
    fab_doc: Mapping[str, Any],
    ruleset: RuleSet,
    *,
    generated_at: str | None = None,
    iteration: int | None = None,
    session: str | None = None,
    facts: Mapping[str, Any] | None = None,
    external: Sequence[Mapping[str, Any]] = (),
) -> Report:
    """Full report: ``{schema, envelope, body}``. Only the envelope depends on time or the caller."""
    body = lint_body(static, placement, routing, intent_doc, fab_doc, ruleset, facts=facts, external=external)
    return {
        "schema": "copperlint/report@0",
        "envelope": make_envelope(body, generated_at=generated_at, iteration=iteration, session=session),
        "body": body,
    }


def _override_rows(
    index: OverrideIndex,
    ran: set[str],
    used: set[tuple[str, str, str, str]],
    matched: set[tuple[str, str, str, str]],
    units: Mapping[str, Mapping[str, str]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Report rows of the per-instance values with their state, and the counts per state."""
    counts = {"applied": 0, "shadowed": 0, "unused": 0, "stale": 0, "inactive": 0}
    rows: list[tuple[tuple[str, str, str, str], dict[str, Any]]] = []

    def row(o: Override, state: str) -> None:
        counts[state] += 1
        item: dict[str, Any] = {
            "entry": o.entry,
            "rule": o.rule,
            "param": o.param,
            "key": o.key.text(),
            "value": o.value,
            "unit": units.get(o.rule, {}).get(o.param, "none"),
            "state": state,
            "cited": o.cited,
            "citations": [
                {k: v for k, v in (("doc", doc), ("page", page)) if v is not None}
                for doc, page in o.citations
            ],
            "source": o.source,
        }
        rows.append((o.row_id(), item))

    for o in index.rows:
        rid = o.row_id()
        if o.stale:
            row(o, "stale")
        elif o.rule not in ran:
            row(o, "inactive")
        elif rid in used:
            row(o, "applied")
        elif rid in matched:
            row(o, "shadowed")
        else:
            row(o, "unused")
    for o in index.inactive:
        row(o, "inactive")
    rows.sort(key=lambda t: t[0])
    return [r for _, r in rows], counts


def _limit_source(lim: Limit) -> dict[str, Any]:
    out: dict[str, Any] = {"param": lim.param, "layer": lim.layer}
    if lim.entry is not None:
        out["entry"] = lim.entry
    if lim.key is not None:
        out["key"] = lim.key.text()
    if lim.keys:
        out["keys"] = [k.text() for k in lim.keys]
    if lim.layer == "instance":
        out["cited"] = lim.cited
    return out


def _param_entry(p: ResolvedParam) -> dict[str, Any]:
    entry: dict[str, Any] = {"value": p.value, "source": p.source}
    if p.origin != "default":
        entry["origin"] = p.origin
    return entry


def _checked_counts(rule: Rule, got: tuple[int, int]) -> tuple[int, int]:
    checked, fired = got
    if not 0 <= fired <= checked:
        raise ValueError(f"{rule.id}: bad instance counts {got}")
    return checked, fired


def _checked(rule: Rule, vs: list[Violation]) -> list[Violation]:
    for v in vs:
        if v.rule != rule.id:
            raise ValueError(f"{rule.id} returned a violation of {v.rule}")
        if (rule.tier == "HARD") != (v.magnitude is not None):
            raise ValueError(f"{rule.id}: violation carries the wrong quantity for tier {rule.tier}")
    return vs


def _violation_dict(
    rule: Rule, v: Violation, priority: Priority | None, weight: float, origin: tuple[int, int]
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": violation_id(v.rule, v.ids, v.discriminator),
        "rule": rule.id,
        "tier": rule.tier,
        "refs": list(v.refs),
        "ids": list(v.ids),
        "measured": convert_measure(v.measured, v.unit),
        "limit": None if v.limit is None else convert_measure(v.limit, v.unit),
        "unit": v.unit,
        "at_mm": [nm_to_mm(v.at[0] + origin[0]), nm_to_mm(v.at[1] + origin[1])],  # KiCad board coordinates
        "hint": rule.hint(v),
        "fix": [{"tool": a.tool, "args": dict(a.args)} for a in rule.fix_actions(v)],
    }
    if v.magnitude is not None:
        row["magnitude_mm"] = nm_to_mm(v.magnitude)
    else:
        row["cost"] = round_cost(weight * (v.cost or 0.0))
    if priority is not None:
        row["priority"] = priority.value
    if v.nets:
        row["nets"] = sorted(v.nets)
    if v.pins:
        row["pins"] = sorted(v.pins)
    if v.side is not None:
        row["side"] = v.side
    if v.limit_ref is not None:
        row["limit_source"] = _limit_source(v.limit_ref)
    return row


def _unknown_key(u: Unknown) -> tuple[str, str, tuple[str, ...], tuple[str, ...]]:
    return (u.kind, u.detail, u.refs, u.ids)


def _unknown_dict(u: Unknown) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": u.kind, "detail": u.detail}
    if u.refs:
        out["refs"] = list(u.refs)
    if u.ids:
        out["ids"] = list(u.ids)
    return out
