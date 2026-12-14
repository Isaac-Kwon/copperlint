"""Approved ``fact_overrides`` change the facts they name and what follows from them; nothing else does."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from facts_builder import board, cap, mcu
from jsonschema import Draft202012Validator

from copperlint.intent.facts import extract_facts
from copperlint.rules.builtin._soft_common import routable_nets

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = json.loads((ROOT / "schemas" / "facts.schema.json").read_text(encoding="utf-8"))


def override(n: str, on: dict[str, str], field: str, value: Any, status: str = "approved") -> dict[str, Any]:
    return {
        "id": n,
        "on": on,
        "field": field,
        "value": value,
        "reason": "the datasheet says so",
        "provenance": {"by": "human", "approved_by": "Jane Doe"},
        "status": status,
    }


def facts(*overrides: dict[str, Any]) -> dict[str, Any]:
    parts = (mcu(), cap("C1", "100n", "+3V3", "GND"))
    intent = {"fact_overrides": list(overrides)} if overrides else None
    return extract_facts(board(*parts), None, intent, {})


def excluded_from_wirelength(*overrides: dict[str, Any]) -> list[str]:
    parts = (mcu(), cap("C1", "100n", "+3V3", "GND"))
    ctx = SimpleNamespace(facts=facts(*overrides), unknown=lambda *a: None)
    return routable_nets(board(*parts), ctx)[1]  # pyright: ignore[reportArgumentType]


def net(out: dict[str, Any], name: str) -> dict[str, Any]:
    return next(n for n in out["nets"] if n["name"] == name)


def part(out: dict[str, Any], ref: str) -> dict[str, Any]:
    return next(c for c in out["components"] if c["ref"] == ref)


def test_every_row_has_evidence_and_proposals_change_nothing() -> None:
    plain = facts()
    assert all(n["evidence"] for n in plain["nets"])
    assert all(c["role_evidence"] for c in plain["components"])
    assert all(d["evidence"] for d in plain["decap_candidates"])
    proposed = facts(override("A", {"net": "+3V3"}, "net_kind", "signal", "proposed"))
    assert json.dumps(proposed) == json.dumps(plain)
    assert json.dumps(facts()) == json.dumps(plain)


@pytest.mark.parametrize("approved_by", ["", "policy:auto", "claude"])
def test_only_a_persons_approval_counts(approved_by: str) -> None:
    entry = override("A", {"net": "+3V3"}, "net_kind", "signal")
    entry["provenance"] = {"by": "human", "approved_by": approved_by}
    assert json.dumps(facts(entry)) == json.dumps(facts())


def test_plane_and_kind_of_a_net() -> None:
    out = facts(
        override("A", {"net": "+3V3"}, "plane_net", True),
        override("B", {"net": "GND"}, "net_kind", "signal"),
    )
    assert net(out, "+3V3")["plane_net"] is True
    assert net(out, "+3V3")["evidence"].endswith("override fact_overrides/A")
    # a ground-named net: only a fact override moves it
    assert net(out, "GND")["kind"] == "signal"
    assert net(out, "GND")["evidence"] == "override fact_overrides/B"
    assert out["decap_candidates"] == []


def test_an_overridden_plane_net_leaves_the_wirelength() -> None:
    assert "+3V3" not in excluded_from_wirelength()
    assert "+3V3" in excluded_from_wirelength(override("A", {"net": "+3V3"}, "plane_net", True))


def test_part_values_and_what_follows() -> None:
    out = facts(
        override("A", {"part": "C1"}, "decap_class", "bulk"),
        override("B", {"part": "C1"}, "height_mm", 1.25),
        override("C", {"part": "C1"}, "package_class", "chip_0603"),
    )
    (decap,) = out["decap_candidates"]
    assert decap["class"] == "bulk"
    assert decap["evidence"].startswith("override fact_overrides/A")
    c1 = part(out, "C1")
    assert (c1["height_mm"], c1["height_nm"], c1["height_source"]) == (1.25, 1_250_000, "override")
    assert c1["package_class"] == "chip_0603"
    assert not [u for u in out["unknowns"] if u.get("component", {}).get("ref") == "C1"]
    assert not list(Draft202012Validator(SCHEMA).iter_errors(json.loads(json.dumps(out))))


def test_role_override_changes_the_decap_pins() -> None:
    out = facts(override("A", {"part": "U1"}, "role", "other"))
    assert part(out, "U1")["role_evidence"] == "override fact_overrides/A"
    assert out["decap_candidates"][0]["class"] == "other"
    assert out["decap_candidates"][0]["pins"] == []
