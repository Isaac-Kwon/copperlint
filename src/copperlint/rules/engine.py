"""Lint engine: runs rules, scores them, and assembles the deterministic report."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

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
from copperlint.rules.base import Priority, Rule, RuleContext, Unknown, Violation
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
    sort_key,
    violation_id,
)
from copperlint.rules.weights import OFF, resolve_priority, rule_weight

__all__ = ["Score", "body_hash", "lint", "lint_body", "page", "score_key", "score_violations"]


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


def _available_inputs(routing: Routing) -> frozenset[str]:
    have: set[str] = set()
    if routing.tracks or routing.arcs:
        have.add("tracks")
    if routing.vias:
        have.add("vias")
    if routing.zones:
        have.add("zones")
    return frozenset(have)


def _manual_items(
    catalog: Sequence[CatalogEntry], intent_doc: Mapping[str, Any], current_state: str
) -> tuple[list[dict[str, Any]], dict[str, int]]:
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
            current = att["state_hash"] == current_state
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
        ruleset.version,
        inputs["routing_hash"],
    )
    available = _available_inputs(routing)
    fab_applied: dict[str, dict[str, Any]] = {}
    unknowns: list[Unknown] = []
    rule_entries: dict[str, dict[str, Any]] = {}
    found: dict[str, list[Violation]] = {}
    weights: dict[str, float] = {}
    priorities: dict[str, Priority | None] = {}

    for rule in ruleset.rules:
        priority = resolve_priority(rule, intent_doc)
        entry: dict[str, Any] = {"version": rule.version, "tier": rule.tier}
        if rule.needs:
            entry["needs"] = sorted(rule.needs)
        entry["params"] = {
            name: {"value": p.default, "source": p.source} for name, p in sorted(rule.params.items())
        }
        rule_entries[rule.id] = entry
        if priority == OFF:
            entry["status"] = "skipped"
            continue
        assert priority is None or isinstance(priority, Priority)
        weight = 0.0
        if priority is not None:
            weight = rule_weight(priority, ruleset.unit_scale.get(rule.id), ruleset.priority_weights)
            entry["priority"] = priority.value
            entry["weight"] = weight
            weights[rule.id] = weight
        priorities[rule.id] = priority
        if not rule.needs <= available:
            entry["status"] = "not_applicable"
            continue
        entry["status"] = "ran"
        ctx = RuleContext(rule.id, weight, fab_doc, fab_applied, unknowns, dict(facts or {}))
        found[rule.id] = _checked(rule, rule.violations(static, placement, routing, intent_doc, ctx))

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
    ext_rows = [dict(v) for v in external]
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

    native = score_violations(found, weights)
    score = Score(
        native.hard_count + ext_count,
        native.hard_magnitude + ext_magnitude,
        math.fsum([native.soft, *ext_terms]),
    )
    manual, manual_counts = _manual_items(ruleset.catalog, intent_doc, state)
    summary: dict[str, Any] = {
        "hard": score.hard_count,
        "hard_magnitude": nm_to_mm(score.hard_magnitude),
        "soft_cost": round_cost(score.soft),
        "by_rule": by_rule,
        "excluded_nets": sorted(n.name for n in static.nets if n.plane_net),
        "unknowns": [_unknown_dict(u) for u in sorted(unknowns, key=_unknown_key)],
        "coverage": coverage(ruleset.catalog),
        "manual": manual_counts,
        "top": [row["id"] for row in items[:TOP_K]],
    }
    return {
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
        "manual": manual,
    }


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
