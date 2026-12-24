"""Coupled runs under the allowance: MS-DIG-AWAY, MS-CLK-ADC (analog_near) and NOISE-3W list them as "needs
simulation" when they are within ``sim_margin_ratio`` of the allowance or on a net an approved ``net_signals``
record marks sensitive. Information only: findings, costs and counts do not change."""

from __future__ import annotations

from typing import Any

import pytest
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import RuleContext, SimItem
from copperlint.rules.builtin import _needs_sim as ns
from copperlint.rules.builtin.ms_clk_adc import MsClkAdc
from copperlint.rules.builtin.ms_dig_away import MsDigAway
from copperlint.rules.builtin.noise_3w import Noise3W
from copperlint.rules.report import sim_id

# ---- the three boards: coupled copper beside the victim (20, 10 and 20 mm) -------------------------------


def dig_board() -> Any:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), "SCLK")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK")], at=(40, 0)),
        ],
        tracks=[trk(0, 0, 20, 0, w=0.2, net="AIN"), trk(0, 0.5, 20, 0.5, w=0.2, net="CLK")],
    )
    return finish(spec)


def dig_intent(*records: dict[str, Any], **more: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "data_converters": [entry(id="ADC1", part="U1", analog_pins=["U1.1"], digital_pins=["U1.2"])],
        "net_classes": [entry(id="N1", nets=["CLK"], kind="clock")],
        **more,
    }
    if records:
        out["net_signals"] = list(records)
    return out


def dig_sim(params: dict[str, Any] | None = None, intent: dict[str, Any] | None = None) -> list[SimItem]:
    b = dig_board()
    rule = MsDigAway()
    ctx = RuleContext(rule.id, 3.0, {}, facts=facts_of(b[0], {"U1": "ic", "U2": "ic"}), params=params or {})
    return rule.needs_simulation(b[0], b[1], b[2], intent if intent is not None else dig_intent(), ctx)


def dig_found(params: dict[str, Any] | None = None, intent: dict[str, Any] | None = None) -> list[Any]:
    b = dig_board()
    return run(
        MsDigAway(),
        b,
        facts=facts_of(b[0], {"U1": "ic", "U2": "ic"}),
        intent=intent if intent is not None else dig_intent(),
        params=params,
    )[0]


def noise_spec() -> BoardSpec:
    nets = ["CLK", "AN"]
    parts = [
        PartSpec(f"K{i}", [PadSpec("1", (0, 0), n, size=(0.4, 0.4))], at=(i * 3.0, 60.0))
        for i, n in enumerate(nets)
    ]
    tracks = [trk(0, 0, 20, 0, w=0.2, net="CLK"), trk(0, 0.5, 10, 0.5, w=0.2, net="AN")]
    return BoardSpec(parts=parts, tracks=tracks)


def noise_intent(*records: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "net_classes": [
            entry(id="FAST", nets=["CLK"], kind="high_speed"),
            entry(id="SENS", nets=["AN"], kind="sensitive"),
        ]
    }
    if records:
        out["net_signals"] = list(records)
    return out


def noise_sim(params: dict[str, Any] | None = None, intent: dict[str, Any] | None = None) -> list[SimItem]:
    b = noise_spec().build()
    rule = Noise3W()
    ctx = RuleContext(rule.id, 3.0, {}, facts=facts_of(b[0]), params=params or {})
    return rule.needs_simulation(b[0], b[1], b[2], intent if intent is not None else noise_intent(), ctx)


def noise_found(params: dict[str, Any] | None = None, intent: dict[str, Any] | None = None) -> list[Any]:
    return run(
        Noise3W(),
        noise_spec().build(),
        intent=intent if intent is not None else noise_intent(),
        params=params,
    )[0]


def clk_board() -> Any:
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "CLK")], at=(0, 0)),
        PartSpec("U2", [PadSpec("1", (0, 0), "CLK"), PadSpec("2", (0, 3), "AIN")], at=(20, 0)),
    ]
    tracks = [trk(0, 0, 20, 0, w=0.2, net="CLK"), trk(-5, 0.5, 25, 0.5, w=0.2, net="AIN")]
    return finish(BoardSpec(parts=parts, tracks=tracks))


def clk_intent(*records: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "data_converters": [entry(id="ADC1", part="U2", analog_pins=["U2.2"], clock_pins=["U2.1"])],
        "clocks": [entry(id="CLK1", source="U1.1", loads=["U2.1"])],
    }
    if records:
        out["net_signals"] = list(records)
    return out


def clk_sim(params: dict[str, Any] | None = None, intent: dict[str, Any] | None = None) -> list[SimItem]:
    b = clk_board()
    rule = MsClkAdc()
    ctx = RuleContext(rule.id, 9.0, {}, facts=facts_of(b[0], {"U1": "ic", "U2": "ic"}), params=params or {})
    return rule.needs_simulation(b[0], b[1], b[2], intent if intent is not None else clk_intent(), ctx)


def clk_found(params: dict[str, Any] | None = None) -> list[Any]:
    b = clk_board()
    return run(
        MsClkAdc(), b, facts=facts_of(b[0], {"U1": "ic", "U2": "ic"}), intent=clk_intent(), params=params
    )[0]


def victim_record(net: str, **kw: Any) -> dict[str, Any]:
    return entry(id="REC1", nets=[net], role="victim", **kw)


TOLERANT = {
    "noise_tolerance_uv": 40,
    "basis": {"noise_tolerance_uv": "datasheet"},
    "cite": {"noise_tolerance_uv": "converter datasheet"},
}

# (simulate, found, allowance param, coupled length in mm, victim net)
CASES: dict[str, Any] = {
    "MS-DIG-AWAY": (dig_sim, dig_found, "max_coupled_mm", 20.0, "AIN", dig_intent),
    "NOISE-3W": (noise_sim, noise_found, "max_parallel_mm", 10.0, "AN", lambda *r: noise_intent(*r)),
    "MS-CLK-ADC": (clk_sim, clk_found, "max_coupled_mm", 20.0, "AIN", lambda *r: clk_intent(*r)),
}
RULES = sorted(CASES)


def allowance_for(x_mm: float, share: float) -> float:
    """The allowance (mm, 6 decimals) at which a run of ``x_mm`` is ``share`` of it."""
    return round(x_mm / share, 6)


# ---- the tests --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("rule", RULES)
def test_near_allowance_boundary(rule: str) -> None:
    sim, _, allow, x, _, _ = CASES[rule]
    assert sim({allow: x / 0.79}) == []  # 0.79 of the allowance
    (at_80,) = sim({allow: allowance_for(x, 0.8)})
    assert at_80.reasons == (ns.NEAR,) and at_80.coupled == nm(x)
    (at_limit,) = sim({allow: x})
    assert at_limit.reasons == (ns.NEAR,)


@pytest.mark.parametrize("rule", RULES)
def test_a_finding_is_not_listed_again(rule: str) -> None:
    sim, found, allow, x, _, _ = CASES[rule]
    over = {allow: round(x - 0.000001, 6)}  # one nm below the run
    assert sim(over) == [] and found(over) != []


@pytest.mark.parametrize("rule", RULES)
def test_no_record_and_well_below_the_allowance_lists_nothing(rule: str) -> None:
    sim, _, allow, x, _, _ = CASES[rule]
    assert sim({allow: x * 2}) == []  # half of the allowance, no record


@pytest.mark.parametrize("rule", ["MS-DIG-AWAY", "NOISE-3W"])
def test_a_sensitive_record_lists_from_the_ratio_of_the_allowance(rule: str) -> None:
    sim, _, allow, x, net, intent = CASES[rule]
    rec = victim_record(net)
    (hit,) = sim({allow: x * 5}, intent(rec))  # exactly 0.2 of the allowance
    assert hit.reasons == (ns.SENSITIVE,) and hit.records == ("REC1",)
    assert sim({allow: x * 5 + 0.000001}, intent(rec)) == []  # just under it
    assert sim({allow: x * 5}, intent()) == []  # the same run without a record is not listed


def test_clock_analog_near_with_a_record() -> None:
    (hit,) = clk_sim({"max_coupled_mm": 100.0}, clk_intent(victim_record("AIN")))
    assert hit.reasons == (ns.SENSITIVE,) and hit.link == "clocks/CLK1|U2.1"
    assert (hit.victim, hit.aggressor) == ("AIN", "CLK")


@pytest.mark.parametrize("rule", RULES)
def test_a_datasheet_tolerance_lifts_the_sensitive_reason(rule: str) -> None:
    sim, _, allow, x, net, intent = CASES[rule]
    assert sim({allow: x * 5}, intent(victim_record(net, **TOLERANT))) == []


@pytest.mark.parametrize("rule", RULES)
def test_ratio_zero_lists_every_coupled_run_of_a_sensitive_victim(rule: str) -> None:
    sim, _, allow, x, net, intent = CASES[rule]
    params = {allow: x * 1000, "sim_margin_ratio": 0}
    (hit,) = sim(params, intent(victim_record(net)))
    assert hit.reasons == (ns.SENSITIVE,)
    assert sim(params, intent()) == []  # near_allowance only at x == allowance
    assert sim({allow: x, "sim_margin_ratio": 0}, intent())[0].reasons == (ns.NEAR,)


@pytest.mark.parametrize("rule", RULES)
def test_item_fields(rule: str) -> None:
    sim, _, allow, x, _, _ = CASES[rule]
    (it,) = sim({allow: x})
    assert it.rule == rule and it.allow == nm(x) and it.layers == ("F.Cu",)
    assert it.widths == (nm(0.2), nm(0.2)) and it.gap == nm(0.3)  # 0.5 pitch minus the 0.2 width
    assert sim_id(rule, it.discriminator).startswith(f"{rule}:sim:")


def test_per_net_override_of_the_margin_ratio_changes_the_listing() -> None:
    lim = entry(id="L1", rule="MS-DIG-AWAY", param="sim_margin_ratio", value=0.1, on={"net": "AIN"})
    params = {"max_coupled_mm": 25.0}  # x is 0.8 of the allowance
    assert len(dig_sim(params)) == 1
    assert dig_sim({"max_coupled_mm": 22.0, "sim_margin_ratio": 0.0}) == []  # 0.909: only at the allowance
    assert len(dig_sim({"max_coupled_mm": 22.0}, dig_intent(limits=[lim]))) == 1  # per-net 0.1 lists 0.909


def test_per_net_override_of_the_allowance_changes_the_listing() -> None:
    lim = entry(id="L1", rule="MS-DIG-AWAY", param="max_coupled_mm", value=25.0, on={"net": "AIN"})
    assert dig_sim({"max_coupled_mm": 100.0}) == []
    assert len(dig_sim({"max_coupled_mm": 100.0}, dig_intent(limits=[lim]))) == 1


def test_findings_are_the_same_with_and_without_the_list() -> None:
    plain = [(v.discriminator, v.measured, v.limit, v.cost) for v in dig_found({"max_coupled_mm": 5.0})]
    dig_sim({"max_coupled_mm": 5.0})
    again = [(v.discriminator, v.measured, v.limit, v.cost) for v in dig_found({"max_coupled_mm": 5.0})]
    assert plain == again and plain


def test_two_runs_and_a_reordered_intent_give_the_same_list() -> None:
    a = entry(id="R1", nets=["AIN"], role="victim")
    b = entry(id="R2", nets=["CLK"], role="aggressor", edge_rise_ps=500, basis={"edge_rise_ps": "heuristic"})
    one = dig_sim({"max_coupled_mm": 25.0}, dig_intent(a, b))
    two = dig_sim({"max_coupled_mm": 25.0}, dig_intent(b, a))
    assert one == two == dig_sim({"max_coupled_mm": 25.0}, dig_intent(a, b))


def test_records_of_one_victim_are_sorted() -> None:
    r1 = entry(id="R1", nets=["AIN"], role="victim")
    r2 = entry(id="R2", nets=["AIN"], role="victim")
    for order in ((r1, r2), (r2, r1)):
        (hit,) = dig_sim({"max_coupled_mm": 100.0}, dig_intent(*order))
        assert hit.records == ("R1", "R2")


def test_a_proposed_record_is_not_read() -> None:
    rec = {**victim_record("AIN"), "status": "proposed"}
    assert dig_sim({"max_coupled_mm": 100.0}, dig_intent(rec)) == []


def test_the_ratio_is_an_exact_fraction() -> None:
    assert ns.ratio_pq(0.2) == (1, 5) and ns.ratio_pq(0) == (0, 1) and ns.ratio_pq(7.0) == (1, 1)
    assert ns.reasons_of(0, 10, (1, 5), None) == () and ns.reasons_of(11, 10, (1, 5), None) == ()
    assert ns.reasons_of(8, 10, (1, 5), None) == (ns.NEAR,) and ns.reasons_of(7, 10, (1, 5), None) == ()


def test_versions_and_the_new_param() -> None:
    from copperlint.rules.registry import REGISTRY

    for rid in RULES:
        rule = REGISTRY.get(rid)
        assert rule.version == 3
        p = rule.params["sim_margin_ratio"]
        assert (p.default, p.minimum, p.maximum, p.unit) == (
            0.2,
            0.0,
            1.0,
            "ratio",
        ) and "(heuristic)" in p.source


@pytest.mark.parametrize("rule", RULES)
def test_a_ratio_above_one_is_refused_not_applied(rule: str) -> None:
    from copperlint.rules.params import ParamError, check_value, resolve_params
    from copperlint.rules.registry import REGISTRY

    r = REGISTRY.get(rule)
    p = r.params["sim_margin_ratio"]
    assert check_value(rule, "sim_margin_ratio", p, 1) == 1
    with pytest.raises(ParamError, match="above the maximum 1"):
        check_value(rule, "sim_margin_ratio", p, 1.5)
    intent = {"rules": {rule: {"status": "approved", "params": {"sim_margin_ratio": 1.5}}}}
    got, issues = resolve_params(r, intent, {})
    assert got["sim_margin_ratio"].value == 0.2 and got["sim_margin_ratio"].origin == "default"
    assert len(issues) == 1 and "above the maximum" in issues[0].detail


def test_the_item_points_at_the_start_of_the_coupled_stretch() -> None:
    """A victim from 0 to 40 mm beside an aggressor from 26 to 30 mm (0.5 mm apart): the item points where the
    aggressor's band starts along the victim, not at the victim segment's first end."""
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), "SCLK")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK")], at=(40, 0)),
        ],
        tracks=[trk(0, 0, 40, 0, w=0.2, net="AIN"), trk(26, 0.5, 30, 0.5, w=0.2, net="CLK")],
    )
    b = finish(spec)
    rule = MsDigAway()
    ctx = RuleContext(
        rule.id, 3.0, {}, facts=facts_of(b[0], {"U1": "ic", "U2": "ic"}), params={"max_coupled_mm": 5.0}
    )
    (it,) = rule.needs_simulation(b[0], b[1], b[2], dig_intent(), ctx)
    # the band is 1.2 mm wide (3 widths each side): it meets the victim sqrt(0.6^2 - 0.5^2) mm before x = 26
    assert abs(it.at[0] - (nm(26) - 331_662)) <= 1 and it.at[1] == 0

    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "CLK")], at=(0, 0)),
        PartSpec("U2", [PadSpec("1", (0, 0), "CLK"), PadSpec("2", (0, 3), "AIN")], at=(20, 0)),
    ]
    tracks = [trk(0, 0, 20, 0, w=0.2, net="CLK"), trk(12, 0.5, 16, 0.5, w=0.2, net="AIN")]
    c = finish(BoardSpec(parts=parts, tracks=tracks))
    clk = MsClkAdc()
    ctx = RuleContext(
        clk.id, 9.0, {}, facts=facts_of(c[0], {"U1": "ic", "U2": "ic"}), params={"max_coupled_mm": 5.0}
    )
    (hit,) = clk.needs_simulation(c[0], c[1], c[2], clk_intent(), ctx)
    assert nm(11) < hit.at[0] < nm(12) and hit.at[1] == 0  # on the clock copper, where the AIN band begins


@pytest.mark.parametrize("reverse", [False, True])
def test_the_stretch_start_carries_across_a_vertex_of_the_victim(reverse: bool) -> None:
    """The victim is two tracks meeting at x = 20 mm; the aggressor runs from 18 to 30 mm beside it. The run
    is one stretch across the vertex, so the item points where the band enters the first track, not at the
    vertex (the start of the longer piece). The second track drawn backwards joins the same way."""
    second = trk(40, 0, 20, 0, w=0.2, net="AIN") if reverse else trk(20, 0, 40, 0, w=0.2, net="AIN")
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), "SCLK")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK")], at=(40, 0)),
        ],
        tracks=[trk(0, 0, 20, 0, w=0.2, net="AIN"), second, trk(18, 0.5, 30, 0.5, w=0.2, net="CLK")],
    )
    b = finish(spec)
    rule = MsDigAway()
    ctx = RuleContext(
        rule.id, 3.0, {}, facts=facts_of(b[0], {"U1": "ic", "U2": "ic"}), params={"max_coupled_mm": 15.0}
    )
    (it,) = rule.needs_simulation(b[0], b[1], b[2], dig_intent(), ctx)
    assert abs(it.at[0] - (nm(18) - 331_662)) <= 1 and it.at[1] == 0


def test_the_report_schema_accepts_the_item_and_refuses_an_unknown_field() -> None:
    import json
    from pathlib import Path

    from jsonschema import Draft202012Validator

    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas" / "report.schema.json").read_text(encoding="utf-8")
    )
    check = Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/needsSim"})
    row = {
        "id": "NOISE-3W:sim:0123456789ab",
        "rule": "NOISE-3W",
        "victim": "AN",
        "aggressor": "CLK",
        "layers": ["F.Cu"],
        "coupled_mm": 10.0,
        "allow_mm": 12.5,
        "gap_mm": 0.3,
        "widths_mm": [0.2, 0.2],
        "at_mm": [0.0, 0.0],
        "reasons": ["near_allowance"],
    }
    assert list(check.iter_errors(row)) == []
    assert list(check.iter_errors({**row, "extra": 1})) != []


# ---- the engine: the body with and without the list --------------------------------------------------------


def dig_body(allowance_mm: float) -> dict[str, Any]:
    from dataclasses import replace

    from copperlint.pipeline import default_ruleset
    from copperlint.rules.engine import lint_body

    b = dig_board()
    full = default_ruleset()
    only = replace(full, rules=tuple(r for r in full.rules if r.id == "MS-DIG-AWAY"))
    lim = entry(id="L9", rule="MS-DIG-AWAY", param="max_coupled_mm", value=allowance_mm, on={"net": "AIN"})
    facts = facts_of(b[0], {"U1": "ic", "U2": "ic"})
    return lint_body(b[0], b[1], b[2], dig_intent(limits=[lim]), {}, only, facts=facts)


def test_the_body_is_the_same_with_the_list_off_and_the_key_is_omitted_when_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on = dig_body(25.0)
    assert len(on["needs_sim"]) == 1 and on["needs_sim"][0]["id"].startswith("MS-DIG-AWAY:sim:")
    monkeypatch.setattr(MsDigAway, "needs_simulation", lambda self, *a, **k: [])
    off = dig_body(25.0)
    assert "needs_sim" not in off
    rest = {k: v for k, v in on.items() if k != "needs_sim"}
    assert rest == off  # violations, summary and every other key


def test_rows_are_sorted_and_a_repeated_id_is_refused() -> None:
    from copperlint.rules.engine import _needs_sim_rows  # pyright: ignore[reportPrivateUsage]
    from copperlint.rules.report import DuplicateViolationId

    def item(victim: str, disc: str) -> SimItem:
        return SimItem("NOISE-3W", disc, victim, "CLK", ("F.Cu",), 1, 2, 3, (4, 4), (0, 0), (ns.NEAR,))

    rows = _needs_sim_rows([item("B", "d2"), item("A", "d1"), item("A", "d0")], (0, 0))
    assert [(r["victim"], r["id"]) for r in rows] == sorted(
        [(r["victim"], r["id"]) for r in rows], key=lambda t: (t[0], t[1])
    )
    assert [r["victim"] for r in rows] == ["A", "A", "B"]
    with pytest.raises(DuplicateViolationId):
        _needs_sim_rows([item("A", "d1"), item("A", "d1")], (0, 0))
