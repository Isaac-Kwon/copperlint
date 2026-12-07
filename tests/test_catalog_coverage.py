"""The rule registry and the rule catalogue must agree; coverage and MANUAL items are reported."""

import re

import numpy as np

import copperlint.rules.builtin  # noqa: F401  (registers the built-in rules)
from copperlint.core.model import BoardStatic, Outline, Placement, Polygon, Routing, StackUp
from copperlint.rules.engine import lint
from copperlint.rules.registry import REGISTRY, RuleSet, coverage, load_catalog

PLANNING_ID = re.compile(r"\b(J-[A-Z]\d+|D-\d{3}|Q-\d{3}|T\d+-\d+|IT-\d+|M\d-AC\d+)\b")


def test_every_registered_rule_is_catalogued_and_marked_implemented() -> None:
    catalog = {e.id: e for e in load_catalog()}
    for rule in REGISTRY.rules():
        assert rule.id in catalog, f"{rule.id} missing from catalog.yaml"
        assert catalog[rule.id].tier == rule.tier
        assert catalog[rule.id].status == "implemented"


def test_implemented_catalog_rows_are_registered() -> None:
    for e in load_catalog():
        if e.status == "implemented" and e.tier != "MANUAL":
            assert e.id in REGISTRY, f"{e.id} is marked implemented but not registered"


def test_catalog_has_no_planning_ids() -> None:
    text = (load_catalog.__globals__["CATALOG_PATH"]).read_text(encoding="utf-8")
    assert not PLANNING_ID.search(text)


def test_catalog_coverage_ratio() -> None:
    catalog = load_catalog()
    cov = coverage(catalog)
    assert cov["catalog_rows"] == len(catalog)
    assert cov["checked"] == sum(1 for e in catalog if e.tier != "MANUAL" and e.status == "implemented")
    assert cov["ratio"] == round(int(cov["checked"]) / len(catalog), 6)


def test_manual_items_in_every_report() -> None:
    catalog = load_catalog()
    ring = Polygon(np.array([[0, 0], [10, 0], [10, 10], [0, 10]]))
    static = BoardStatic((), (), StackUp((), 1_600_000))
    placement = Placement(
        np.zeros(0, dtype=np.int64),
        np.zeros(0, dtype=np.int64),
        np.zeros(0, dtype=np.int64),
        np.zeros(0, dtype=np.int8),
        np.zeros(0, dtype=np.bool_),
        Outline(ring),
    )
    ruleset = RuleSet.from_registry(REGISTRY, catalog, "0.1.0")
    body = lint(static, placement, Routing(), {}, {}, ruleset, generated_at="2026-12-07T12:00:00Z")["body"]
    expected = sorted(e.id for e in catalog if e.tier == "MANUAL")
    assert expected
    assert [m["item"] for m in body["manual"]] == expected
    assert body["summary"]["coverage"] == coverage(catalog)
