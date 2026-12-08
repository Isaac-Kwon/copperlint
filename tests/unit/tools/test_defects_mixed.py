"""Mixed-signal defect generators on a small synthetic board with approved intent."""
# ruff: noqa: E501

from __future__ import annotations

import zlib

from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset
from copperlint.tools import defects as D

OUTLINE = '(gr_rect (start 0 0) (end 60 40) (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts") (uuid "e1"))\n'


def part(
    ref: str,
    x: float,
    y: float,
    pads: list[tuple[str, str, str]],
    *,
    value: str = "x",
    lib: str = "Lib:Part",
    extra: str = "",
) -> str:
    """``pads``: (number, pin function or "", net or "")."""
    out = ""
    for i, (num, fn, net) in enumerate(pads):
        f = f'(pinfunction "{fn}")' if fn else ""
        n = f'(net "{net}")' if net else ""
        out += f'(pad "{num}" smd rect (at {i * 1.5} 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask") {f} {n} (uuid "{ref}-p{num}"))\n'
    return f"""(footprint "{lib}" (layer "F.Cu") (uuid "00000000-0000-0000-0000-{zlib.crc32(ref.encode()):012d}")
 (at {x} {y})
 (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS"))
 (property "Value" "{value}" (at 0 0 0) (layer "F.Fab"))
 {extra}
 (attr smd)
 {out}
 (fp_rect (start -1 -1) (end 12 1) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd") (uuid "{ref}-c"))
)
"""


def board(*parts: str) -> str:
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness 1.6)) (paper "A4")\n'
        '(layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n(setup)\n' + OUTLINE + "".join(parts) + ")\n"
    )


def entry(**kw: object) -> dict[str, object]:
    return {"provenance": {"by": "human"}, "status": "approved", **kw}


def build() -> D.BoardCtx:
    adc = [
        ("1", "AIN0", "/AIN0"), ("2", "REFP", "/VREF"), ("3", "AGND", "GNDA"), ("4", "DGND", "GNDD"),
        ("5", "SCLK", "/SCLK"), ("6", "DOUT", "/DOUT"),
    ]  # fmt: skip
    text = board(
        part("U1", 20, 20, adc, value="ADS1115"),
        part("U2", 45, 10, [("1", "", "+5V"), ("2", "", "/VREF"), ("3", "", "GNDA")], value="REF5025"),
        part(
            "C1", 21.5, 21.5, [("1", "", "/VREF"), ("2", "", "GNDA")], value="10u", lib="Capacitor_SMD:C_0603"
        ),
        part(
            "FB1", 21, 24, [("1", "", "GNDA"), ("2", "", "GNDD")], value="Ferrite", lib="Inductor_SMD:L_0603"
        ),
        part(
            "U3",
            10,
            35,
            [("1", "", "/SCLK"), ("2", "", "/DOUT"), ("3", "", "/MISC"), ("4", "", "GNDD")],
            value="MCU",
        ),
        part("U4", 40, 35, [("1", "", "/MISC"), ("2", "", "GNDD")], value="LOGIC"),
    )
    rr = parse_board(text)
    facts = extract_facts(rr.static, rr.routing, None, {})
    intent: dict[str, object] = {
        "schema": "copperlint/intent@0",
        "data_converters": [
            entry(
                id="ADC1",
                part="U1",
                analog_pins=["U1.1"],
                reference_pins=["U1.2"],
                digital_pins=["U1.5", "U1.6"],
            )
        ],
        "references": [entry(id="REF1", part="U2", output_pin="U2.2", load_pins=["U1.2"], caps=["C1"])],
        "ground_domains": [
            entry(
                id="GD",
                domains=[
                    {"name": "a", "role": "analog", "nets": ["GNDA"]},
                    {"name": "d", "role": "digital", "nets": ["GNDD"]},
                ],
                bridge={"parts": ["FB1"], "kind": "ferrite"},
                star_point="U1",
            )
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


def run_kind(ctx: D.BoardCtx, kind: str) -> list[tuple[str, str]]:
    assert ctx.ruleset is not None
    out: list[tuple[str, str]] = []
    for r in D.generate(ctx, [kind], 1):
        if isinstance(r, D.Skip):
            out.append((r.magnitude, "skipped"))
        else:
            out.append((r.magnitude, "detected" if D.run_defect(ctx, r, ctx.ruleset).detected else "missed"))
    return out


def test_kinds_are_registered() -> None:
    assert D.RULE_OF_KIND["ref_cap_far"] == "REF-TOPO"
    assert D.RULE_OF_KIND["tie_far"] == "STAR-TIE"
    assert D.RULE_OF_KIND["dig_under"] == "AN-DIG-UNDER"
    assert {"ref_cap_far", "tie_far", "dig_under"} <= set(D.GENERATORS)


def test_reference_cap_moved_away_is_detected_and_the_control_is_quiet() -> None:
    res = dict(run_kind(build(), "ref_cap_far"))
    assert res["1.1x"] == res["2x"] == res["5x"] == "detected"
    assert res["0.9x control"] == "missed"  # the rule stays quiet just below the limit


def test_bridge_part_moved_from_the_star_point_is_detected() -> None:
    res = dict(run_kind(build(), "tie_far"))
    assert res["2x"] == res["5x"] == "detected"
    assert res["0.9x control"] == "missed"


def test_foreign_digital_copper_under_the_converter_is_detected() -> None:
    res = dict(run_kind(build(), "dig_under"))
    assert set(res.values()) == {"detected"} and len(res) == 3


def test_without_intent_entries_every_magnitude_is_a_skip_with_a_reason() -> None:
    ctx = build()
    ctx.intent = {"schema": "copperlint/intent@0"}
    for kind in ("ref_cap_far", "tie_far", "dig_under"):
        assert {s for _, s in run_kind(ctx, kind)} == {"skipped"}


def test_generation_is_deterministic() -> None:
    a = [
        (r.kind, r.magnitude, getattr(r, "intended_nm", None))
        for r in D.generate(build(), None, 1)
        if r.kind in ("ref_cap_far", "tie_far", "dig_under")
    ]
    b = [
        (r.kind, r.magnitude, getattr(r, "intended_nm", None))
        for r in D.generate(build(), None, 1)
        if r.kind in ("ref_cap_far", "tie_far", "dig_under")
    ]
    assert a == b and a
