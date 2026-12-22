"""The I-9 table of router terms against the registered rules (no rule implements a term yet)."""

from __future__ import annotations

import pytest

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.rules.base import CopperMove, CopperShapingRule, FieldSpec, NetSpec, PathSpec
from copperlint.rules.copper_terms import (
    I9_TERMS,
    TERM_RULE_IDS,
    check_registry,
    check_table,
    check_terms,
    rows_for,
    term_kind,
)
from copperlint.rules.registry import REGISTRY, Registry, RegistryError


def test_table_matches_registered_rules() -> None:
    assert check_table(REGISTRY.rules()) == []


def test_no_rule_without_a_row_declares_terms() -> None:
    assert check_registry(REGISTRY.rules()) == []


def test_key_fields_are_not_terms() -> None:
    assert "ROUTE-OPEN" not in TERM_RULE_IDS
    assert len({(r.rule, r.kind) for r in I9_TERMS}) == len(I9_TERMS)


def _field(rule: str, kind: str = "at_least") -> FieldSpec:
    return FieldSpec(rule, 65536, kind, ("F.Cu",), "nets", ("A",), ("B",), 1000, 0, 65536)  # type: ignore[arg-type]


def test_term_kinds_and_validation() -> None:
    f = _field("NOISE-3W")
    p = PathSpec("ROUTE-VIA", 65536, "vias", ("A",), 2, 65536)
    n = NetSpec("TIMING-LEN", 65536, "hard", "skew", (("A", "B"),), 1000, 0)
    assert [term_kind(t) for t in (f, p, n)] == ["field:at_least", "path:vias", "net:skew"]
    assert check_terms(REGISTRY.get("NOISE-3W"), [f]) == []
    assert check_terms(REGISTRY.get("ROUTE-VIA"), [p]) == []
    assert check_terms(REGISTRY.get("TIMING-LEN"), [n]) == []
    assert check_terms(REGISTRY.get("ROUTE-VIA"), [f])  # wrong rule and wrong kind
    assert check_terms(REGISTRY.get("HS-BEND"), [p])  # vias term on a bend rule


def test_every_row_names_a_rule_with_a_term_kind() -> None:
    for r in I9_TERMS:
        assert rows_for(r.rule)
        assert r.kind.split(":")[0] in ("field", "path", "net")


class _Fake:
    """A rule that declares a term without an I-9 row."""

    id = "ZZ-FAKE"
    tier = "SOFT"
    version = 1
    default_priority = None
    params: dict[str, object] = {}
    needs: frozenset[str] = frozenset()

    def copper_terms(self, *a: object) -> list[object]:
        return []

    def copper_shaping(self, term: object, move: CopperMove) -> int:
        return 0


def test_registry_refuses_rule_with_terms_but_no_row() -> None:
    assert isinstance(_Fake(), CopperShapingRule)
    with pytest.raises(RegistryError):
        Registry().register(_Fake())  # type: ignore[arg-type]


def test_rows_expose_a_separate_measure_callable() -> None:
    """Every row names a measure callable apart from ``violations``, except the listed rules."""
    import importlib

    missing: list[str] = []
    for r in I9_TERMS:
        if not r.measure_fn:
            missing.append(r.rule)
            continue
        mod = importlib.import_module("copperlint.rules.builtin." + r.rule.lower().replace("-", "_"))
        assert callable(getattr(mod, r.measure_fn, None)), (r.rule, r.measure_fn)
    assert sorted(set(missing)) == ["ROUTE-VIA"]
