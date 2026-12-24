"""The net_signals reader and the speed rank (``rules/builtin/_signal.py``): approved entries only, merge of
two records, victim fields from a datasheet only, unknowns, category defaults and the rank order."""

from __future__ import annotations

from typing import Any

import pytest
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish

from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _signal as sg

KINDS = {"GND": "ground", "VDD": "power"}


def board():  # noqa: ANN201
    parts = [
        PartSpec(
            "U1",
            [
                PadSpec("1", (0, 0), "CLK_X"),
                PadSpec("2", (1, 0), "GPIO1"),
                PadSpec("3", (2, 0), "AIN"),
                PadSpec("4", (3, 0), "SPI_Q"),
                PadSpec("5", (4, 0), "GND"),
                PadSpec("6", (5, 0), "VDD"),
            ],
            at=(0, 0),
        ),
        PartSpec("U2", [PadSpec("1", (0, 0), "GPIO2"), PadSpec("2", (1, 0), "GPIO1")], at=(20, 0)),
    ]
    return finish(BoardSpec(parts=parts))


def ctx_of(static: Any) -> RuleContext:
    return RuleContext("SIGNAL", 0.0, {}, facts=facts_of(static, kinds=KINDS))


def rec_entry(eid: str, nets: list[str], **kw: Any) -> dict[str, Any]:
    return entry(id=eid, nets=nets, **kw)


def read(*entries: dict[str, Any]) -> tuple[dict[str, sg.SignalRec], RuleContext]:
    static, _, _ = board()
    ctx = ctx_of(static)
    return sg.net_signals(static, {"net_signals": list(entries)}, ctx), ctx


def test_only_approved_entries_are_read_and_globs_resolve_in_name_order() -> None:
    proposed = rec_entry(
        "P", ["GPIO1"], edge_rise_ps=100, basis={"edge_rise_ps": "heuristic"}, status="proposed"
    )
    ok = rec_entry("A", ["GPIO*"], edge_rise_ps=2000, basis={"edge_rise_ps": "heuristic"})
    recs, ctx = read(proposed, ok)
    assert list(recs) == ["GPIO1", "GPIO2"]
    assert recs["GPIO1"].edge_rise_ps == 2000 and recs["GPIO1"].ids == ("A",)
    assert not ctx.unknowns


def test_a_net_that_is_not_on_the_board_is_an_unknown() -> None:
    _, ctx = read(rec_entry("A", ["NOPE", "GPIO1"], edge_rise_ps=500, basis={"edge_rise_ps": "heuristic"}))
    (u,) = ctx.unknowns
    assert u.kind == "SIGNAL:net_missing" and "net_signals/A" in u.detail and "'NOPE'" in u.detail
    assert u.ids == ()  # a record is not a component: the report schema allows only component ids there


def test_two_records_keep_the_conservative_value_and_name_both_records() -> None:
    a = rec_entry(
        "A",
        ["GPIO1"],
        role="aggressor",
        edge_rise_ps=2000,
        swing_mv=1800,
        basis={"edge_rise_ps": "heuristic", "swing_mv": "heuristic"},
    )
    b = rec_entry(
        "B",
        ["GPIO1"],
        role="victim",
        edge_rise_ps=500,
        swing_mv=3300,
        noise_tolerance_uv=40,
        basis={"edge_rise_ps": "heuristic", "swing_mv": "heuristic", "noise_tolerance_uv": "datasheet"},
        cite={"noise_tolerance_uv": "ADC datasheet table 3"},
    )
    recs, ctx = read(a, b)
    r = recs["GPIO1"]
    assert (r.edge_rise_ps, r.swing_mv, r.noise_tolerance_uv, r.role) == (500, 3300, 40, "both")
    assert r.ids == ("A", "B") and r.cite_of("noise_tolerance_uv") == "ADC datasheet table 3"
    (u,) = ctx.unknowns
    assert u.kind == "SIGNAL:net_in_two_records" and u.refs == ("GPIO1",) and u.ids == ()
    assert "net_signals/A and net_signals/B" in u.detail


def test_a_victim_field_without_a_datasheet_basis_is_dropped() -> None:
    e = rec_entry(
        "V",
        ["AIN"],
        role="victim",
        bandwidth_khz=500,
        noise_tolerance_uv=38,
        basis={"bandwidth_khz": "heuristic", "noise_tolerance_uv": "datasheet"},
        cite={"noise_tolerance_uv": "ADC datasheet, section 8.2"},
    )
    recs, ctx = read(e)
    assert recs["AIN"].bandwidth_khz is None and recs["AIN"].noise_tolerance_uv == 38
    (u,) = ctx.unknowns
    assert u.kind == "SIGNAL:victim_field_not_datasheet" and "net_signals/V: bandwidth_khz" in u.detail
    assert u.ids == ()


def test_a_report_with_every_signal_unknown_validates_against_the_schema() -> None:
    import json
    from pathlib import Path

    from jsonschema import Draft202012Validator, FormatChecker
    from mixed_support import trk

    import copperlint.rules.builtin  # noqa: F401
    from copperlint.rules.engine import lint
    from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

    # one routed net in two records, a pattern that names no net and a victim field without a datasheet
    parts = [
        PartSpec("R0", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
        PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(20, 0)),
    ]
    static, pl, routing = BoardSpec(parts=parts, tracks=[trk(0, 0, 20, 0, net="N")]).build()
    a = rec_entry("A", ["N", "NOPE"], edge_rise_ps=500, basis={"edge_rise_ps": "heuristic"})
    b = rec_entry(
        "B",
        ["N"],
        role="victim",
        edge_rise_ps=2000,
        bandwidth_khz=500,
        basis={"edge_rise_ps": "heuristic", "bandwidth_khz": "heuristic"},
    )
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    intent = {"net_signals": [a, b]}
    report = lint(static, pl, routing, intent, {}, ruleset, generated_at="2026-01-01T00:00:00Z")
    rows = [u for u in report["body"]["summary"]["unknowns"] if u["kind"].startswith("SIGNAL:")]
    assert sorted(u["kind"] for u in rows) == [
        "SIGNAL:net_in_two_records",
        "SIGNAL:net_missing",
        "SIGNAL:victim_field_not_datasheet",
    ]
    assert all("ids" not in u for u in rows)
    root = Path(__file__).resolve().parents[4]
    schema = json.loads((root / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
    check = Draft202012Validator(schema, format_checker=FormatChecker())
    assert [e.message for e in check.iter_errors(report)] == []


@pytest.mark.parametrize("case", ["routed", "unrouted", "route_detour_off"])
def test_record_notes_are_listed_once_whether_or_not_route_detour_runs(case: str) -> None:
    from mixed_support import trk

    import copperlint.rules.builtin  # noqa: F401
    from copperlint.rules.engine import lint
    from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

    parts = [
        PartSpec("R0", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
        PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(20, 0)),
    ]
    tracks = [] if case == "unrouted" else [trk(0, 0, 20, 0, net="N")]
    static, pl, routing = BoardSpec(parts=parts, tracks=tracks).build()
    a = rec_entry("A", ["N", "NOPE"], edge_rise_ps=500, basis={"edge_rise_ps": "heuristic"})
    b = rec_entry("B", ["N"], edge_rise_ps=2000, basis={"edge_rise_ps": "heuristic"})
    intent: dict[str, Any] = {"net_signals": [a, b]}
    if case == "route_detour_off":
        intent["priorities"] = {"rules": {"ROUTE-DETOUR": "off"}}
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    body = lint(static, pl, routing, intent, {}, ruleset, generated_at="2026-01-01T00:00:00Z")["body"]
    status = body["ruleset"]["rules"]["ROUTE-DETOUR"].get("status")
    assert status == {"routed": "ran", "unrouted": "not_applicable", "route_detour_off": "skipped"}[case]
    rows = [u for u in body["summary"]["unknowns"] if u["kind"].startswith("SIGNAL:")]
    assert sorted(u["kind"] for u in rows) == ["SIGNAL:net_in_two_records", "SIGNAL:net_missing"]


def test_record_issues_is_empty_without_approved_records() -> None:
    static, _, _ = board()
    assert sg.record_issues(static, {}) == ()
    proposed = rec_entry("P", ["NOPE"], status="proposed")
    assert sg.record_issues(static, {"net_signals": [proposed]}) == ()
    (u,) = sg.record_issues(static, {"net_signals": [rec_entry("A", ["NOPE"])]})
    assert u.kind == "SIGNAL:net_missing" and u.ids == ()


def test_unknown_victim_is_intolerant_and_a_datasheet_number_lifts_it() -> None:
    assert not sg.intolerant(None) and sg.intolerant(None, quiet_net=True)
    recs, _ = read(rec_entry("V", ["AIN"], role="victim"))
    assert sg.intolerant(recs["AIN"])
    recs, _ = read(
        rec_entry(
            "V",
            ["AIN"],
            role="victim",
            noise_tolerance_uv=40,
            basis={"noise_tolerance_uv": "datasheet"},
            cite={"noise_tolerance_uv": "ADC datasheet"},
        )
    )
    assert not sg.intolerant(recs["AIN"])


def test_bad_numbers_are_unknown_not_zero() -> None:
    recs, _ = read(rec_entry("A", ["GPIO1"], edge_rise_ps=0, swing_mv=True, toggle_khz=-1))
    r = recs["GPIO1"]
    assert (r.edge_rise_ps, r.swing_mv, r.toggle_khz) == (None, None, None)


def test_knee_and_rank_steps() -> None:
    assert sg.knee_khz(500) == 700_000 and sg.knee_khz(20000) == 17_500
    assert [sg.rank_of_edge(p) for p in (500, 1000, 1001, 10000, 10001)] == [3, 3, 2, 2, 1]


def test_default_records_are_heuristic_unless_the_intent_says_otherwise() -> None:
    d = sg.default_record(sg.CAT_FAST)
    assert d["edge_rise_ps"] == 500 and d["swing_mv"] == 3300 and set(d["basis"].values()) == {"heuristic"}
    assert "cite" not in d
    d = sg.default_record(
        sg.CAT_CLOCK_STATED, clock_id="CLK", rise_time_ns=0.8, io_rail_mv=1800, io_rail_cite="net_classes/N"
    )
    assert d["edge_rise_ps"] == 800 and d["swing_mv"] == 1800
    assert d["basis"] == {"edge_rise_ps": "intent", "swing_mv": "intent"}
    assert d["cite"] == {"edge_rise_ps": "clocks/CLK", "swing_mv": "net_classes/N"}
    assert sg.default_record(sg.CAT_SLOW)["edge_rise_ps"] == 20000
    assert sg.default_record(sg.CAT_MEDIUM)["edge_rise_ps"] == 2000


def test_speed_rank_without_records_uses_the_sections_then_slow() -> None:
    static, _, _ = board()
    intent: dict[str, Any] = {
        "net_classes": [entry(id="C", nets=["CLK_X"], kind="clock")],
        "interfaces": [entry(id="I", profile="builtin:spi@1", bind={"nets": ["SPI_Q"]})],
    }
    ranks = sg.speed_rank(static, intent, ctx_of(static))
    assert ranks == {"AIN": 1, "CLK_X": 3, "GND": 0, "GPIO1": 1, "GPIO2": 1, "SPI_Q": 2, "VDD": 0}


def test_speed_rank_record_decides_first_and_a_victim_is_quiet() -> None:
    static, _, _ = board()
    intent: dict[str, Any] = {
        "net_classes": [entry(id="C", nets=["CLK_X"], kind="clock")],
        "net_signals": [
            rec_entry("S1", ["CLK_X"], edge_rise_ps=20000, basis={"edge_rise_ps": "heuristic"}),
            rec_entry("S2", ["GPIO1"], edge_rise_ps=900, basis={"edge_rise_ps": "heuristic"}),
            rec_entry("S3", ["GPIO2"], role="victim"),
            rec_entry("S4", ["SPI_Q"], edge_rise_ps=5000, basis={"edge_rise_ps": "heuristic"}),
        ],
    }
    ranks = sg.speed_rank(static, intent, ctx_of(static))
    assert (ranks["CLK_X"], ranks["GPIO1"], ranks["GPIO2"], ranks["SPI_Q"]) == (1, 3, 0, 2)
    proposed = {**intent, "net_signals": [{**intent["net_signals"][0], "status": "proposed"}]}
    assert sg.speed_rank(static, proposed, ctx_of(static))["CLK_X"] == 3  # not read: the class decides


def test_speed_rank_clock_rise_time_steps() -> None:
    static, _, _ = board()
    intent: dict[str, Any] = {"clocks": [entry(id="K", source="U1.2", loads=["U2.1"], rise_time_ns=5)]}
    ranks = sg.speed_rank(static, intent, ctx_of(static))
    assert ranks["GPIO1"] == 2 and ranks["GPIO2"] == 2
    intent = {"clocks": [entry(id="K", source="U1.2", loads=["U2.1"])]}
    ranks = sg.speed_rank(static, intent, ctx_of(static))
    assert ranks["GPIO1"] == 3 and ranks["GPIO2"] == 3


def test_analog_and_guard_nets_stay_quiet_unless_the_record_says_aggressor() -> None:
    static, _, _ = board()
    slow = {"edge_rise_ps": 20000, "basis": {"edge_rise_ps": "heuristic"}}
    intent: dict[str, Any] = {
        "net_classes": [entry(id="A", nets=["AIN"], kind="analog")],
        "guards": [entry(id="G", guard="GPIO2", guarded=["SPI_Q"])],
        "net_signals": [
            rec_entry("S1", ["AIN"], role="both", **slow),
            rec_entry("S2", ["GPIO1"], **slow),
            rec_entry("S3", ["GPIO2"], role="aggressor", **slow),
        ],
    }
    ranks = sg.speed_rank(static, intent, ctx_of(static))
    assert ranks["AIN"] == 0  # both keeps the victim protection on an analog net
    assert ranks["SPI_Q"] == 0 and ranks["GPIO1"] == 1
    assert ranks["GPIO2"] == 1  # a guard whose record says aggressor ranks by its edge
    intent["net_signals"] = [rec_entry("S1", ["AIN"], **slow)]  # no role
    assert sg.speed_rank(static, intent, ctx_of(static))["AIN"] == 0


def test_a_merged_victim_and_aggressor_record_keeps_a_quiet_net_at_zero() -> None:
    static, _, _ = board()
    intent: dict[str, Any] = {
        "net_classes": [entry(id="A", nets=["AIN"], kind="analog")],
        "net_signals": [
            rec_entry("V", ["AIN"], role="victim"),
            rec_entry("A", ["AIN"], role="aggressor", edge_rise_ps=500, basis={"edge_rise_ps": "heuristic"}),
        ],
    }
    assert sg.speed_rank(static, intent, ctx_of(static))["AIN"] == 0


def test_a_stated_clock_rise_time_beats_the_name_and_intent_beats_the_name() -> None:
    static, _, _ = board()
    # CLK_X has a fast name; the clocks entry states 50 ns, so it is slow, not 3
    intent: dict[str, Any] = {"clocks": [entry(id="K", source="U1.1", loads=["U2.1"], rise_time_ns=50)]}
    ranks = sg.speed_rank(static, intent, ctx_of(static))
    assert ranks["CLK_X"] == 1 and ranks["GPIO2"] == 1
    intent = {"clocks": [entry(id="K", source="U1.1", loads=["U2.1"], rise_time_ns=5)]}
    assert sg.speed_rank(static, intent, ctx_of(static))["CLK_X"] == 2
    # SPI_Q is not fast by name here; a name with SCK on an spi interface ranks as the interface row (2)
    intent = {"interfaces": [entry(id="I", profile="builtin:spi@1", bind={"nets": ["SPI_SCK"]})]}
    static2 = _spi_board()
    assert sg.speed_rank(static2, intent, ctx_of(static2))["SPI_SCK"] == 2
    assert sg.speed_rank(static2, {}, ctx_of(static2))["SPI_SCK"] == 3  # name only: still fast


def _spi_board() -> Any:
    parts = [PartSpec("U1", [PadSpec("1", (0, 0), "SPI_SCK"), PadSpec("2", (1, 0), "GND")], at=(0, 0))]
    return finish(BoardSpec(parts=parts))[0]


# --------------------------------------------------------------------------- nets the intent marks analog

DIG_U1 = entry(id="DIG", kind="digital", components=["U1"])
"""U1 alone in a digital partition: every net that touches only U1 among the parts is digital by inference."""


def _ranks(intent: dict[str, Any], *nets: str, facts: dict[str, Any] | None = None) -> list[tuple[Any, ...]]:
    """Per net ``(speed rank, source, yield rank, yield source)``."""
    static, _, _ = board()
    ctx = RuleContext("SIGNAL", 0.0, {}, facts=facts or facts_of(static, kinds=KINDS))
    speed = sg.speed_ranked(static, intent, ctx)
    yld = sg.yield_ranked(static, intent, ctx)
    return [(*speed[n], *yld[n]) for n in nets]


def test_a_sensor_chain_net_is_quiet_without_an_analog_partition() -> None:
    assert _ranks({}, "AIN", "GPIO2") == [(1, "default", 1, "default")] * 2
    intent = {"sensor_chains": [entry(id="S", p="AIN", n="GPIO2")]}
    assert _ranks(intent, "AIN", "GPIO2") == [(0, "analog", 0, "analog")] * 2


def test_a_symmetric_pair_net_is_quiet_without_an_analog_partition() -> None:
    intent = {"symmetric_pairs": [entry(id="P", nets=["AIN+GPIO2"])]}
    assert _ranks(intent, "AIN", "GPIO2") == [(0, "analog", 0, "analog")] * 2


def test_a_converter_analog_pin_in_a_digital_partition_is_quiet_with_its_claim_as_source() -> None:
    adc = entry(id="ADC", part="U1", analog_pins=["U1.3"], digital_pins=["U1.4"])
    assert _ranks({"data_converters": [adc]}, "AIN") == [(0, "quiet", 0, "quiet")]
    intent = {"partitions": [DIG_U1], "data_converters": [adc]}
    assert _ranks(intent, "AIN", "SPI_Q") == [
        (0, "conflict:converter:ADC", 0, "conflict:converter:ADC"),
        (2, "converter:ADC", 2, "converter:ADC"),
    ]


def test_an_analog_class_on_a_net_of_a_digital_partition_is_quiet() -> None:
    intent = {"partitions": [DIG_U1], "net_classes": [entry(id="AN", kind="analog", nets=["AIN"])]}
    assert _ranks(intent, "AIN", "GPIO1") == [
        (0, "conflict:class:AN", 0, "conflict:class:AN"),
        (1, "default", 1, "default"),
    ]


def test_a_net_claimed_analog_and_digital_keeps_its_speed_for_the_lint_and_never_gives_way() -> None:
    intent = {
        "net_classes": [
            entry(id="SE", kind="sensitive", nets=["CLK_X"]),
            entry(id="CK", kind="clock", nets=["CLK_X"]),
        ]
    }
    assert _ranks(intent, "CLK_X") == [(3, "class:CK", 0, "conflict:class:SE")]
    record = {"edge_rise_ps": 900, "basis": {"edge_rise_ps": "heuristic"}, "role": "aggressor"}
    intent["net_signals"] = [rec_entry("R", ["CLK_X"], **record)]
    assert _ranks(intent, "CLK_X") == [(3, "record:R", 3, "record:R")], (
        "an aggressor record ranks by its edge"
    )


def test_crystal_nets_never_give_way_whatever_their_speed() -> None:
    static, _, _ = board()
    facts = facts_of(static, kinds=KINDS)
    keys = {fp.ref: fp.key for fp in static.footprints}
    facts["crystals"] = [
        {"component": {"id": keys["U2"], "ref": "U2"}, "clock_pins": [{"id": keys["U1"], "pad": "1"}]}
    ]
    assert sg.crystal_nets(static, facts) == {"CLK_X": "U2", "GPIO1": "U2"}, "GPIO2 reaches no other pad"
    assert _ranks({}, "CLK_X", "GPIO1", "GPIO2", facts=facts) == [
        (3, "name", 0, "crystal:U2"),
        (1, "default", 0, "crystal:U2"),
        (1, "default", 1, "default"),
    ]


def test_an_analog_marked_net_with_a_speed_of_its_own_keeps_it_for_the_lint_and_never_gives_way() -> None:
    """A sensor chain or symmetric pair net that a class or a converter digital pin also ranks keeps that rank
    in the lint (ROUTE-DETOUR still judges it) and ranks 0 for the router only."""
    hs = entry(id="HS", kind="high_speed", nets=["GPIO2"])
    intent = {"symmetric_pairs": [entry(id="P", nets=["AIN+GPIO2"])], "net_classes": [hs]}
    assert _ranks(intent, "GPIO2") == [(3, "class:HS", 0, "analog")]
    ck = entry(id="CK", kind="clock", nets=["GPIO2"])
    intent = {"sensor_chains": [entry(id="S", p="AIN", n="GPIO2")], "net_classes": [ck]}
    assert _ranks(intent, "GPIO2") == [(3, "class:CK", 0, "analog")]
    adc = entry(id="ADC", part="U1", analog_pins=["U1.3"], digital_pins=["U1.4"])
    intent = {"symmetric_pairs": [entry(id="P", nets=["AIN+SPI_Q"])], "data_converters": [adc]}
    assert _ranks(intent, "SPI_Q") == [(2, "converter:ADC", 0, "analog")]
