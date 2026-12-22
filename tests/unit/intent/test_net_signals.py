"""``net_signals``: schema, the intent linter's checks, merge identity and the approval policy."""

from __future__ import annotations

from typing import Any

import pytest
from intent_support import board, clone, doc, entry

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.intent.approval import ApprovalError, parse_policy
from copperlint.intent.lint import CheckContext, check, schema_findings
from copperlint.intent.merge import merge_proposal

STATIC, PLACEMENT = board()


def rec(id_: str = "S1", **over: Any) -> dict[str, Any]:
    e = entry(
        id_,
        nets=["SIG"],
        role="aggressor",
        edge_rise_ps=2000,
        toggle_khz=10000,
        swing_mv=3300,
        basis={"edge_rise_ps": "heuristic", "toggle_khz": "intent", "swing_mv": "heuristic"},
        cite={"toggle_khz": "clocks/CLK"},
    )
    e.update(over)
    return e


def with_(*records: dict[str, Any], classes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    d = clone(doc())
    d["net_signals"] = list(records)
    if classes:
        d["net_classes"] = [*d["net_classes"], *classes]
    return d


def codes(d: dict[str, Any]) -> list[str]:
    return [f.code for f in check(d, CheckContext(static=STATIC, placement=PLACEMENT))]


def test_a_complete_record_has_no_finding() -> None:
    d = with_(rec())
    assert not schema_findings(d)
    assert not [c for c in codes(d) if c.startswith("signal-")]


@pytest.mark.parametrize(
    "over",
    [
        {"edge_rise_ps": 0},
        {"edge_rise_ps": 1.5},
        {"swing_mv": 0},
        {"toggle_khz": -1},
        {"noise_tolerance_uv": 0},
        {"bandwidth_khz": 2.5},
        {"role": "both_ways"},
        {"nets": []},
        {"basis": {"edge_rise_ps": "guess"}},
        {"basis": {"other": "heuristic"}},
        {"cite": {"edge_rise_ps": ""}},
        {"unknown_field": 1},
    ],
)
def test_schema_rejects_bad_records(over: dict[str, Any]) -> None:
    assert schema_findings(with_(rec(**over)))


def test_zero_toggle_and_a_record_with_only_a_role_are_valid() -> None:
    assert not schema_findings(
        with_(
            rec(
                toggle_khz=0,
                basis={"edge_rise_ps": "heuristic", "toggle_khz": "heuristic", "swing_mv": "heuristic"},
                cite={},
            )
        )
    )
    assert not schema_findings(with_(entry("V", nets=["SIG"], role="victim")))


def test_basis_and_citation_checks() -> None:
    assert "signal-basis-missing" in codes(with_(rec(basis={"edge_rise_ps": "heuristic"})))
    assert "signal-basis-orphan" in codes(
        with_(
            rec(
                basis={
                    "edge_rise_ps": "heuristic",
                    "toggle_khz": "intent",
                    "swing_mv": "heuristic",
                    "bandwidth_khz": "heuristic",
                }
            )
        )
    )
    assert "signal-cite-missing" in codes(with_(rec(cite={})))
    assert "signal-cite-missing" in codes(with_(rec(cite={"toggle_khz": "  "})))


def test_a_victims_band_and_tolerance_are_datasheet_only() -> None:
    v = entry("V", nets=["SIG"], role="victim", noise_tolerance_uv=40, bandwidth_khz=500)
    bad = {
        **v,
        "basis": {"noise_tolerance_uv": "heuristic", "bandwidth_khz": "intent"},
        "cite": {"bandwidth_khz": "x"},
    }
    assert codes(with_(bad)).count("signal-victim-guess") == 2
    good = {
        **v,
        "basis": {"noise_tolerance_uv": "datasheet", "bandwidth_khz": "datasheet"},
        "cite": {"noise_tolerance_uv": "ADC datasheet table 5", "bandwidth_khz": "ADC datasheet table 5"},
    }
    assert not [c for c in codes(with_(good)) if c.startswith("signal-")]


def test_a_record_that_contradicts_a_net_class_is_a_warning() -> None:
    victim_on_usb = entry("V", nets=["USB_P"], role="victim")
    findings = check(with_(victim_on_usb), CheckContext(static=STATIC, placement=PLACEMENT))
    (f,) = [f for f in findings if f.code == "signal-class-conflict"]
    assert f.severity == "warning" and f.entry == "net_signals/V"
    analog = entry("NC_AN", nets=["SIG"], kind="analog")
    fast = rec("S2", basis={"edge_rise_ps": "heuristic", "toggle_khz": "intent", "swing_mv": "heuristic"})
    assert "signal-class-conflict" in codes(with_(fast, classes=[analog]))
    slow = rec("S3", edge_rise_ps=20000)
    assert "signal-class-conflict" not in codes(with_(slow, classes=[analog]))
    quiet_victim = entry("V2", nets=["SIG"], role="victim")
    assert "signal-class-conflict" not in codes(with_(quiet_victim, classes=[analog]))


def test_an_unknown_net_is_reported() -> None:
    assert "unknown-net" in codes(with_(rec(nets=["NOT_A_NET"])))


def test_merge_adds_the_record_as_a_proposal_and_never_touches_an_approved_one() -> None:
    base = clone(doc())
    res = merge_proposal(base, {"schema": base["schema"], "net_signals": [rec()]}, static=STATIC)
    assert res.added == ["net_signals/S1"] and res.doc["net_signals"][0]["status"] == "proposed"
    approved = {**res.doc, "net_signals": [{**res.doc["net_signals"][0], "status": "approved"}]}
    approved["net_signals"][0]["provenance"] = {"by": "human", "approved_by": "Jane Doe"}
    again = merge_proposal(
        approved, {"schema": base["schema"], "net_signals": [rec(edge_rise_ps=100)]}, static=STATIC
    )
    assert again.doc["net_signals"][0] == approved["net_signals"][0]


def test_no_policy_auto_approves_net_signals() -> None:
    policy: dict[str, Any] = {
        "schema": "copperlint/approval-policy@0",
        "auto_approve": [{"name": "all", "kinds": ["net_signals"], "by": ["ai"]}],
    }
    with pytest.raises(ApprovalError):
        parse_policy("test", policy)
