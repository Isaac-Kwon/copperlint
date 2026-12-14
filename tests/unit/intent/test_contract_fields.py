"""Fact overrides, fab levels, citation checks and allowances: schema and lint."""

from __future__ import annotations

from typing import Any

import pytest
from intent_support import board, clone, doc, entry

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.intent.lint import CheckContext, check, schema_findings
from copperlint.rules.registry import REGISTRY

STATIC, PLACEMENT = board()
AT = "2026-12-14T10:00:00Z"
QUOTE = {"ref_text": "a fab process page", "quote": "vias in pads are filled and capped"}


def with_(section: str, *entries: Any) -> dict[str, Any]:
    return {**clone(doc()), section: list(entries)}


def override(on: dict[str, str], field: str, value: Any) -> dict[str, Any]:
    return entry("O1", on=on, field=field, value=value, reason="the datasheet says so")


@pytest.mark.parametrize(
    ("on", "field", "value", "ok"),
    [
        ({"net": "VCC"}, "plane_net", True, True),
        ({"net": "VCC"}, "net_kind", "power", True),
        ({"part": "C_DEC"}, "decap_class", "bulk", True),
        ({"part": "C_DEC"}, "height_mm", 1.2, True),
        ({"part": "C_DEC"}, "plane_net", True, False),
        ({"net": "VCC"}, "role", "ic", False),
        ({"part": "C_DEC"}, "height_mm", 0, False),
        ({"part": "C_DEC"}, "pins", "1", False),
    ],
)
def test_fact_overrides(on: dict[str, str], field: str, value: Any, ok: bool) -> None:
    assert (not schema_findings(with_("fact_overrides", override(on, field, value)))) is ok


def test_fab_levels_and_citation_checks() -> None:
    d = clone(doc())
    d["project"]["fab_levels"] = {"min_clearance": "preferred"}
    d["groups"][0]["citations"] = [{**QUOTE, "checked_by": "Jane Doe", "checked_at": AT}]
    assert not schema_findings(d)
    del d["groups"][0]["citations"][0]["checked_at"]
    assert schema_findings(d)
    d = clone(doc())
    d["project"]["fab_levels"] = {"min_clearance": "soft"}
    assert schema_findings(d)


def allow(rule: str, basis: str, **extra: Any) -> dict[str, Any]:
    return entry(
        "L1", rule=rule, param="allow", value=True, on={"part": "C_DEC"}, allowance={"basis": basis}, **extra
    )


def codes(d: dict[str, Any]) -> set[str]:
    ctx = CheckContext(
        static=STATIC,
        placement=PLACEMENT,
        rules=[REGISTRY.get(r) for r in ("VIA-IN-PAD", "HARD-OVERLAP", "HARD-PAD-SHORT")],
        allowable={"VIA-IN-PAD": ("fab_process", "datasheet"), "HARD-OVERLAP": ("mechanical", "engineering")},
    )
    return {f.code for f in check(d, ctx) if f.code.startswith(("allowance", "hard-case", "unknown-param"))}


def test_allowances() -> None:
    assert codes(with_("limits", allow("VIA-IN-PAD", "datasheet", citations=[QUOTE]))) == set()
    assert codes(with_("limits", allow("VIA-IN-PAD", "datasheet"))) == {"allowance-basis-missing"}
    assert codes(with_("limits", allow("HARD-OVERLAP", "mechanical", note="stacked modules"))) == set()
    assert codes(with_("limits", allow("HARD-OVERLAP", "mechanical", note="short"))) == {
        "allowance-basis-missing"
    }
    assert codes(with_("limits", allow("HARD-OVERLAP", "datasheet"))) == {"allowance-not-allowable"}
    assert codes(with_("limits", allow("HARD-PAD-SHORT", "engineering"))) == {"allowance-not-allowable"}


def test_an_allowance_is_an_allow_limit() -> None:
    bad = {**allow("VIA-IN-PAD", "datasheet"), "param": "exempt"}
    assert schema_findings(with_("limits", bad))


def test_a_hard_case_set_aside_without_a_basis_warns() -> None:
    plain = entry("L1", rule="HARD-OVERLAP", param="exempt", value=True, on={"pair": ["U_MCU", "C_DEC"]})
    assert codes(with_("limits", plain)) == {"hard-case-without-basis"}
