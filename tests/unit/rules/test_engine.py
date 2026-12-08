import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator, FormatChecker
from sample_rules import MinDistance, Spread, make_board

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules import report as rep
from copperlint.rules.base import Delta, Move, Priority, Rule, RuleContext, Violation
from copperlint.rules.engine import lint, lint_body, score_violations
from copperlint.rules.registry import (
    CatalogEntry,
    Registry,
    RegistryError,
    RuleSet,
    coverage,
    load_catalog,
    parse_catalog,
)
from copperlint.rules.weights import PRIORITY_WEIGHTS, UnitScale, resolve_priority, rule_weight

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = json.loads((ROOT / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
STATE_A = "sha256:" + "a" * 64
STATE_B = "sha256:" + "b" * 64

CATALOG = (
    CatalogEntry("TEST-MINDIST", "HARD", "placement", "M1", "implemented"),
    CatalogEntry("TEST-SPREAD", "SOFT", "placement", "M1", "implemented"),
    CatalogEntry("FUTURE-RULE", "SOFT", "placement", "M9", "planned"),
    CatalogEntry("MANUAL-B", "MANUAL", "both", "M1", "planned", "Second", "Look."),
    CatalogEntry("MANUAL-A", "MANUAL", "both", "M1", "planned", "First"),
)
INTENT: dict[str, Any] = {"schema": "copperlint/intent@0", "attestations": []}
FAB: dict[str, Any] = {"schema": "copperlint/fab@0", "name": "x@2026-12", "values": {}}


def ruleset(**kw: Any) -> RuleSet:
    reg = Registry()
    reg.register(MinDistance())
    reg.register(Spread())
    return RuleSet.from_registry(reg, CATALOG, "0.1.0", **kw)


def run(n: int = 8, intent: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    static, placement, routing = make_board(n)
    return lint(
        static,
        placement,
        routing,
        INTENT if intent is None else intent,
        FAB,
        ruleset(**kw),
        generated_at="2026-12-07T12:00:00Z",
    )


# ---------------------------------------------------------------- registry and catalogue
def test_registry_rejects_duplicates_and_bad_rules() -> None:
    reg = Registry()
    reg.register(MinDistance())
    with pytest.raises(RegistryError):
        reg.register(MinDistance())
    bad = Spread()
    bad.default_priority = None
    with pytest.raises(RegistryError):
        Registry().register(bad)
    assert reg.ids() == ("TEST-MINDIST",)


def test_catalog_validation() -> None:
    entries = load_catalog()
    assert len(entries) == len({e.id for e in entries})
    with pytest.raises(RegistryError):
        parse_catalog(
            {
                "rules": [
                    {
                        "id": "MANUAL-X",
                        "tier": "SOFT",
                        "stage": "both",
                        "milestone": "M1",
                        "status": "planned",
                    }
                ]
            }
        )
    row = {"id": "AAA", "tier": "SOFT", "stage": "both", "milestone": "M1", "status": "planned"}
    with pytest.raises(RegistryError):
        parse_catalog({"rules": [row, row]})


def test_coverage_is_implemented_over_total() -> None:
    cov = coverage(CATALOG)
    assert cov == {"catalog_rows": 5, "checked": 2, "manual": 2, "ratio": 0.4}


# ---------------------------------------------------------------- weights
def test_priority_weights() -> None:
    assert dict(PRIORITY_WEIGHTS) == {"P1": 9, "P2": 3, "P3": 1}
    assert rule_weight(Priority.P1, None) == 9
    assert rule_weight(Priority.P2, UnitScale(0.5, "fixture set")) == 1.5
    with pytest.raises(ValueError):
        UnitScale(0, "x")


def test_priority_resolution() -> None:
    rule: Rule = Spread()
    assert resolve_priority(rule, {}) == Priority.P2
    assert resolve_priority(rule, {"priorities": {"rules": {"TEST-SPREAD": "P1"}}}) == Priority.P1
    assert resolve_priority(rule, {"priorities": {"rules": {"TEST-SPREAD": "off"}}}) == "off"
    assert resolve_priority(MinDistance(), {"priorities": {"rules": {"TEST-MINDIST": "P1"}}}) is None


def test_intent_priority_changes_weight_and_off_skips() -> None:
    body = run(intent={**INTENT, "priorities": {"rules": {"TEST-SPREAD": "P1"}}})["body"]
    assert body["ruleset"]["rules"]["TEST-SPREAD"]["weight"] == 9
    body = run(intent={**INTENT, "priorities": {"rules": {"TEST-SPREAD": "off"}}})["body"]
    assert body["ruleset"]["rules"]["TEST-SPREAD"]["status"] == "skipped"
    assert "TEST-SPREAD" not in body["summary"]["by_rule"]
    assert not [v for v in body["violations"] if v["rule"] == "TEST-SPREAD"]


def test_unit_scale_multiplies_weight() -> None:
    base = run()["body"]
    scaled = run(unit_scale={"TEST-SPREAD": UnitScale(2.0, "fixture")})["body"]
    assert scaled["ruleset"]["rules"]["TEST-SPREAD"]["weight"] == 6
    assert scaled["summary"]["soft_cost"] == pytest.approx(2 * base["summary"]["soft_cost"], abs=2e-6)


# ---------------------------------------------------------------- report
def test_report_validates_and_is_summary_first() -> None:
    report = run()
    VALIDATOR.validate(report)
    body = report["body"]
    s = body["summary"]
    assert s["hard"] > 0 and s["soft_cost"] > 0 and s["hard_magnitude"] > 0
    assert set(s["by_rule"]) == {"TEST-MINDIST", "TEST-SPREAD"}
    assert s["top"] == [v["id"] for v in body["violations"][:10]]
    assert body["page"] == {
        "offset": 0,
        "limit": len(body["violations"]),
        "total": len(body["violations"]),
        "next_offset": None,
    }
    assert report["envelope"]["body_hash"] == rep.body_hash(body)
    assert rep.score_key(s) == (s["hard"], s["hard_magnitude"], s["soft_cost"])


def test_order_and_ids() -> None:
    vs = run(12)["body"]["violations"]
    keys = [rep.sort_key(v) for v in vs]
    assert keys == sorted(keys)
    assert [v["tier"] for v in vs] == sorted(v["tier"] for v in vs)  # HARD before SOFT
    assert len({v["id"] for v in vs}) == len(vs)
    for v in vs:
        assert v["id"] == rep.violation_id(v["rule"], v["ids"], "")


def test_violation_id_ignores_values_and_id_order() -> None:
    a = rep.violation_id("R-X", ["/b", "/a"], "d")
    assert a == rep.violation_id("R-X", ["/a", "/b"], "d")
    assert a != rep.violation_id("R-X", ["/a", "/b"], "e")
    assert len(a.split(":")[1]) == 12


def test_ids_survive_moves() -> None:
    static, placement, routing = make_board(8)
    moved = placement.with_pose(0, x=int(placement.x[0]) + 1_000)
    a = lint_body(static, placement, routing, INTENT, FAB, ruleset())
    b = lint_body(static, moved, routing, INTENT, FAB, ruleset())
    ids_a = {v["id"] for v in a["violations"]}
    ids_b = {v["id"] for v in b["violations"]}
    assert len(ids_a & ids_b) >= len(ids_a) - 2


def test_duplicate_violation_id_is_an_error() -> None:
    class Twice(Spread):
        id = "TEST-TWICE"

        def violations(
            self, static: BoardStatic, placement: Placement, routing: Routing, intent: Any, ctx: RuleContext
        ) -> list[Violation]:
            vs = super().violations(static, placement, routing, intent, ctx)[:1]
            return [
                Violation(self.id, v.ids, v.refs, "", v.measured, v.limit, v.unit, v.at, cost=v.cost)
                for v in vs * 2
            ]

    reg = Registry()
    reg.register(Twice())
    static, placement, routing = make_board(8)
    with pytest.raises(rep.DuplicateViolationId):
        lint_body(static, placement, routing, INTENT, FAB, RuleSet.from_registry(reg, CATALOG, "0.1.0"))


def test_rounding_and_units() -> None:
    v = run()["body"]["violations"][0]
    assert v["unit"] == "mm"
    assert v["measured"] == pytest.approx(round(v["measured"], 6))
    assert rep.convert_measure(1_500_000, "mm") == 1.5
    assert rep.convert_measure(2_500_000_000_000, "mm2") == 2.5
    assert rep.convert_measure(30_500, "deg") == 30.5
    assert rep.convert_measure(250_000, "ratio") == 0.25
    assert rep.convert_measure(3, "count") == 3


def test_deterministic_across_hash_seeds() -> None:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from test_engine import run; from copperlint.rules.report import body_hash;"
        "print(body_hash(run(10)['body']))"
    )
    outs = {
        subprocess.run(
            [sys.executable, "-c", code, str(Path(__file__).parent)],
            env={"PYTHONHASHSEED": seed, "PATH": "", "SYSTEMROOT": "C:/Windows"},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("0", "1", "12345")
    }
    assert len(outs) == 1 and outs.pop().startswith("sha256:")


def test_body_independent_of_envelope_and_repeatable() -> None:
    a = run()
    b = copy.deepcopy(a)
    b["envelope"]["generated_at"] = "2030-01-01T00:00:00Z"
    b["envelope"]["iteration"] = 9
    assert rep.body_bytes(a["body"]) == rep.body_bytes(run()["body"])
    assert a["envelope"]["body_hash"] == run()["envelope"]["body_hash"]


def test_growing_outline_changes_no_soft_cost() -> None:
    static, placement, routing = make_board(8)
    big = Placement(
        placement.x,
        placement.y,
        placement.rot,
        placement.side,
        placement.locked,
        make_board(8, outline_half=90_000_000)[1].outline,
    )
    rs = ruleset()
    a = lint_body(static, placement, routing, INTENT, FAB, rs)["summary"]
    b = lint_body(static, big, routing, INTENT, FAB, rs)["summary"]
    assert (a["hard"], a["soft_cost"], a["by_rule"]) == (b["hard"], b["soft_cost"], b["by_rule"])


def test_plane_nets_listed_sorted() -> None:
    static, placement, routing = make_board(4, plane_nets=True)
    body = lint_body(static, placement, routing, INTENT, FAB, ruleset())
    assert body["summary"]["excluded_nets"] == ["+3V3", "GND"]


def test_not_applicable_without_tracks() -> None:
    class NeedsTracks(Spread):
        id = "TEST-NEEDSTRACKS"
        needs = frozenset({"tracks"})

    reg = Registry()
    reg.register(NeedsTracks())
    static, placement, routing = make_board(8)
    body = lint_body(static, placement, routing, INTENT, FAB, RuleSet.from_registry(reg, CATALOG, "0.1.0"))
    entry = body["ruleset"]["rules"]["TEST-NEEDSTRACKS"]
    assert entry["status"] == "not_applicable" and entry["needs"] == ["tracks"]
    assert body["violations"] == []
    assert "TEST-NEEDSTRACKS" not in body["summary"]["by_rule"]


def test_unknowns_and_fab_applied() -> None:
    class Probe(Spread):
        id = "TEST-PROBE"

        def violations(
            self, static: BoardStatic, placement: Placement, routing: Routing, intent: Any, ctx: RuleContext
        ) -> list[Violation]:
            ctx.unknown("height", "no height", refs=("R1",))
            ctx.fab_value("edge_clearance", unit="mm", default=0.3, default_source="rule default")
            ctx.fab_value("min_clearance", unit="mm", default=0.2, default_source="rule default")
            return []

    reg = Registry()
    reg.register(Probe())
    fab = {
        **FAB,
        "values": {
            "edge_clearance": {
                "unit": "mm",
                "hard_min": 0.3,
                "preferred": 0.5,
                "source": {"title": "Fab page", "retrieved": "2026-12-01"},
            }
        },
    }
    static, placement, routing = make_board(4)
    report = lint(
        static,
        placement,
        routing,
        INTENT,
        fab,
        RuleSet.from_registry(reg, CATALOG, "0.1.0"),
        generated_at="2026-12-07T12:00:00Z",
    )
    VALIDATOR.validate(report)
    applied = report["body"]["fab_applied"]
    assert applied["edge_clearance"]["level"] == "preferred" and applied["edge_clearance"]["value"] == 0.5
    assert applied["min_clearance"]["level"] == "rule_default"
    assert report["body"]["summary"]["unknowns"] == [
        {"kind": "height", "detail": "no height", "refs": ["R1"]}
    ]


# ---------------------------------------------------------------- manual tier
def test_manual_items_in_every_report_sorted() -> None:
    for n in (0, 3):
        body = run(n)["body"]
        assert [m["item"] for m in body["manual"]] == ["MANUAL-A", "MANUAL-B"]
        assert all(m["tier"] == "MANUAL" and m["state"] == "unattested" for m in body["manual"])
        assert body["summary"]["manual"] == {"unattested": 2, "attested": 0, "stale": 0, "failed": 0}
        assert body["summary"]["coverage"]["manual"] == 2


def test_manual_attestation_states() -> None:
    state = run()["body"]["state_hash"]

    def att(item: str, at: str, sh: str, verdict: str) -> dict[str, str]:
        return {"item": item, "by": "o", "at": at, "state_hash": sh, "verdict": verdict}

    intent = {
        **INTENT,
        "attestations": [
            att("MANUAL-A", "2026-12-07T10:00:00Z", STATE_A, "pass"),
            att("MANUAL-A", "2026-12-07T11:00:00Z", state, "fail"),
            att("MANUAL-B", "2026-12-07T11:00:00Z", STATE_B, "pass"),
        ],
    }
    # attestations are outside the intent hash, so the state hash is unchanged
    report = run(intent=intent)
    VALIDATOR.validate(report)
    body = report["body"]
    assert body["state_hash"] == state
    states = {m["item"]: m["state"] for m in body["manual"]}
    assert states == {"MANUAL-A": "attested", "MANUAL-B": "stale"}
    assert body["summary"]["manual"] == {"unattested": 0, "attested": 1, "stale": 1, "failed": 1}
    assert body["summary"]["soft_cost"] == run()["body"]["summary"]["soft_cost"]  # never scored


def test_scoped_attestation_stays_current_until_its_scope_changes() -> None:
    from copperlint.intent.lint import make_scope

    static, placement, routing = make_board(8)
    refs = [fp.ref for fp in static.footprints]
    scope = make_scope(static, placement, INTENT, [refs[0]], [])
    att = {
        "item": "MANUAL-A",
        "by": "o",
        "at": "2026-12-07T10:00:00Z",
        "state_hash": STATE_A,  # not the board's state: only the scope decides
        "verdict": "pass",
        "scope": scope,
    }
    intent = {**INTENT, "attestations": [att]}

    def state_of(report: dict[str, Any]) -> str:
        return {m["item"]: m["state"] for m in report["body"]["manual"]}["MANUAL-A"]

    assert state_of(run(intent=intent)) == "attested"
    stale = {**INTENT, "attestations": [{**att, "scope": {**scope, "hash": STATE_B}}]}
    assert state_of(run(intent=stale)) == "stale"
    # the same attestation without a scope is a full-board one and does not match this state
    unscoped = {**INTENT, "attestations": [{k: v for k, v in att.items() if k != "scope"}]}
    assert state_of(run(intent=unscoped)) == "stale"


# ---------------------------------------------------------------- paging
def test_paging() -> None:
    report = run(12)
    total = report["body"]["page"]["total"]
    assert total > 5
    p1 = rep.page(report, 0, 5)
    VALIDATOR.validate(p1)
    assert p1["body"]["summary"] == report["body"]["summary"]
    assert p1["body"]["violations"] == report["body"]["violations"][:5]
    assert p1["body"]["page"] == {
        "offset": 0,
        "limit": 5,
        "total": total,
        "next_offset": 5,
        "page_chars": rep.DEFAULT_PAGE_CHARS,
    }
    assert p1["envelope"]["body_hash"] == rep.body_hash(p1["body"])
    last = rep.page(report, total - 2, 5)
    assert last["body"]["page"]["next_offset"] is None and len(last["body"]["violations"]) == 2
    assert rep.page(report, total + 3, 5)["body"]["violations"] == []
    with pytest.raises(ValueError):
        rep.page(report, -1, 5)
    with pytest.raises(ValueError):
        rep.page(p1, 0, 5)  # not a full report


def test_example_report_still_valid_and_hash_rule() -> None:
    ex = json.loads((ROOT / "schemas" / "examples" / "report.example.json").read_text(encoding="utf-8"))
    assert ex["envelope"]["body_hash"] == rep.body_hash(ex["body"])


# ---------------------------------------------------------------- full evaluation = sum of deltas
def _full(static: BoardStatic, placement: Placement, rules: list[Rule], weights: dict[str, float]):  # noqa: ANN202
    found = {
        r.id: r.violations(
            static, placement, Routing(), INTENT, RuleContext(r.id, weights.get(r.id, 0.0), FAB)
        )
        for r in rules
    }
    return score_violations(found, weights)


move_strategy = st.tuples(
    st.integers(0, 11),
    st.integers(0, 11),
    st.integers(-30_000_000, 30_000_000),
    st.integers(-30_000_000, 30_000_000),
    st.integers(-30_000_000, 30_000_000),
    st.integers(-30_000_000, 30_000_000),
    st.booleans(),
)


@pytest.mark.parametrize("n", [6, 12])
@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(data=st.lists(move_strategy, min_size=1, max_size=8))
def test_full_evaluation_equals_sum_of_deltas(
    n: int, data: list[tuple[int, int, int, int, int, int, bool]]
) -> None:
    static, placement, _ = make_board(n)
    rules: list[Rule] = [MinDistance(), Spread()]
    weights = {"TEST-SPREAD": 9.0}
    ctxs = {r.id: RuleContext(r.id, weights.get(r.id, 0.0), FAB) for r in rules}
    states = {r.id: r.prepare(static, placement, Routing(), INTENT, ctxs[r.id]) for r in rules}
    before = _full(static, placement, rules, weights)
    total = Delta()
    for i, j, x1, y1, x2, y2, swap in data:
        i, j = i % n, j % n
        if swap and i != j:
            move = Move((i, j), (x1, x2), (y1, y2), (0, 0), (0, 0))
        else:
            move = Move((i,), (x1,), (y1,), (0,), (0,))
        for r in rules:
            total = total + r.delta_cost(states[r.id], move)
            states[r.id] = r.apply(states[r.id], move)
        for row, x, y in zip(move.rows, move.x, move.y, strict=True):
            placement = placement.with_pose(row, x=x, y=y)
    after = _full(static, placement, rules, weights)
    assert after.hard_count - before.hard_count == total.hard_count
    assert after.hard_magnitude - before.hard_magnitude == total.hard_magnitude
    scale = max(1.0, abs(before.soft), abs(after.soft))
    assert abs((after.soft - before.soft) - total.soft) <= 1e-9 * scale


def test_delta_does_not_mutate_state() -> None:
    static, placement, _ = make_board(6)
    r = Spread()
    state = r.prepare(static, placement, Routing(), INTENT, RuleContext(r.id, 3.0, FAB))
    snapshot = copy.deepcopy(state)
    r.delta_cost(state, Move((0,), (5_000_000,), (5_000_000,), (0,), (0,)))
    assert state == snapshot
