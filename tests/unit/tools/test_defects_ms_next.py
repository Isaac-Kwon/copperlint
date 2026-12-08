# ruff: noqa: E501
"""Registration of the converter-interface defect generators."""

from __future__ import annotations

from test_defects_mixed import board, entry, part

from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset
from copperlint.tools import defects as D
from copperlint.tools import defects_ms_next as M


def test_generators_are_registered_with_their_rules() -> None:
    for kind, rule in M.RULE_OF_KIND_MS_NEXT.items():
        assert kind in D.GENERATORS and D.RULE_OF_KIND[kind] == rule
    assert set(M.GENERATORS_MS_NEXT) == set(M.RULE_OF_KIND_MS_NEXT)
    assert set(M.RULE_OF_KIND_MS_NEXT.values()) == {
        "ACNET-CHECK",
        "MS-OUT-DAMP",
        "MS-INPUT-CHAIN",
        "MS-IC-ORIENT",
        "REF-TOPO",
        "REF-STRESS",
    }


def build(with_connector: bool = True) -> D.BoardCtx:
    dac = [
        ("1", "VOUTA", "/OUTA"), ("2", "AGND", "GNDA"), ("3", "REFOUT", "/REFOUT"), ("4", "DGND", "GNDD"),
        ("5", "SCLK", "/SCLK"), ("6", "SDIN", "/SDIN"),
    ]  # fmt: skip
    parts = [
        part("U1", 20, 20, dac, value="AD5764"),
        part(
            "C1",
            21.5,
            21.5,
            [("1", "", "/REFOUT"), ("2", "", "GNDA")],
            value="100n",
            lib="Capacitor_SMD:C_0603",
        ),
        part("U2", 40, 30, [("1", "", "+5V"), ("2", "", "/VREF"), ("3", "", "GNDA")], value="REF5025"),
        part("C2", 44, 30, [("1", "", "/VREF"), ("2", "", "GNDA")], value="10u", lib="Capacitor_SMD:C_0603"),
        part("R1", 30, 8, [("1", "", "/VREF"), ("2", "", "/OUTA")], value="10k", lib="Resistor_SMD:R_0603"),
    ]
    if with_connector:
        parts.append(
            part(
                "J1",
                56,
                30,
                [("1", "", "/OUTA"), ("2", "", "GNDA")],
                value="Conn",
                lib="Connector_PinHeader_2.54mm:PinHeader_1x02",
            )
        )
    rr = parse_board(board(*parts))
    facts = extract_facts(rr.static, rr.routing, None, {})
    intent: dict[str, object] = {
        "schema": "copperlint/intent@0",
        "references": [
            entry(id="RI", part="U1", internal=True, output_pin="U1.3", load_pins=["U1.3"]),
            entry(id="RX", part="U2", output_pin="U2.2", load_pins=["R1.1"], caps=["C2"]),
        ],
    }
    rs = D.default_run_ruleset(default_ruleset())
    base = D.lint_state(rr.static, rr.placement, rr.routing, intent, facts, rs)
    ctx = D.BoardCtx(
        "syn",
        rr.static,
        rr.placement,
        rr.routing,
        intent,
        facts,
        base,
        D.Limits.of(rs, intent, rr.routing),
        "0",
    )
    ctx.ruleset = rs
    return ctx


def run_kind(ctx: D.BoardCtx, kind: str) -> dict[str, str]:
    assert ctx.ruleset is not None
    out: dict[str, str] = {}
    for r in D.generate(ctx, [kind], 1):
        if isinstance(r, D.Skip):
            out[r.magnitude] = "skipped"
        else:
            out[r.magnitude] = "detected" if D.run_defect(ctx, r, ctx.ruleset).detected else "missed"
    return out


def test_internal_reference_cap_moved_away_is_detected_and_the_control_is_quiet() -> None:
    res = run_kind(build(), "intref_cap_far")
    assert res["1.1x"] == res["2x"] == res["5x"] == "detected", res
    assert res["0.9x control"] == "missed"


def test_reference_moved_toward_a_connector_is_detected_and_the_control_is_quiet() -> None:
    res = run_kind(build(), "refstress_near")
    assert res["0.9x"] == res["0.5x"] == res["0.2x"] == "detected", res
    assert res["1.1x control"] == "missed"


def test_new_generators_skip_without_their_entries() -> None:
    ctx = build()
    ctx.intent = {"schema": "copperlint/intent@0"}
    for kind in ("intref_cap_far", "refstress_near"):
        assert set(run_kind(ctx, kind).values()) == {"skipped"}
    assert set(run_kind(build(with_connector=False), "refstress_near").values()) == {"skipped"}
