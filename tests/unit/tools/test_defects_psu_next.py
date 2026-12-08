"""Converter-supply defect generators on a small synthetic buck stage with approved intent."""
# ruff: noqa: E501

from __future__ import annotations

from board_support import board, part

from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset
from copperlint.tools import defects as D
from copperlint.tools import defects_psu_next as P

CAP = "Capacitor_SMD:C_0603"
RES = "Resistor_SMD:R_0603"


def build(cap_order_ok: bool = True) -> D.BoardCtx:
    small_x, big_x = (23, 30) if cap_order_ok else (30, 23)
    text = board(
        part(
            "U1",
            20,
            20,
            [("1", "SW", "/SW"), ("2", "VIN", "+12V"), ("3", "GND", "GND"), ("4", "FB", "/FB")],
            value="REG",
        ),
        part("L1", 30, 20, [("1", "", "/SW"), ("2", "", "+3V3")], value="4.7u", lib="Inductor_SMD:L_1210"),
        part("C1", small_x, 22, [("1", "", "+12V"), ("2", "", "GND")], value="100n", lib=CAP),
        part("C2", big_x, 22, [("1", "", "+12V"), ("2", "", "GND")], value="22u", lib=CAP),
        part("R1", 23, 18, [("1", "", "+3V3"), ("2", "", "/FB")], value="31.6k", lib=RES),
        part("R2", 24.5, 17, [("1", "", "/FB"), ("2", "", "GND")], value="10k", lib=RES),
    )
    rr = parse_board(text)
    facts = extract_facts(rr.static, rr.routing, None, {})
    intent: dict[str, object] = {
        "schema": "copperlint/intent@0",
        "regulators": [
            {
                "id": "R1",
                "ic": "U1",
                "switch_nets": ["/SW"],
                "inductor": "L1",
                "input_net": "+12V",
                "input_caps": ["C1", "C2"],
                "output_net": "+3V3",
                "feedback_pin": "U1.4",
                "divider": ["R1", "R2"],
                "provenance": {"by": "human"},
                "status": "approved",
            }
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


def test_generators_are_registered_with_their_rules() -> None:
    for kind, rule in P.RULE_OF_KIND_PSU_NEXT.items():
        assert kind in D.GENERATORS and D.RULE_OF_KIND[kind] == rule
    assert set(P.GENERATORS_PSU_NEXT) == set(P.RULE_OF_KIND_PSU_NEXT)


def test_cin_far_fires_and_control_is_quiet() -> None:
    res = dict(run_kind(build(), "cin_far"))
    assert res and {v for k, v in res.items() if "control" not in k} == {"detected"}
    assert all(v != "detected" for k, v in res.items() if "control" in k)


def test_fbnode_far_fires_and_control_is_quiet() -> None:
    res = dict(run_kind(build(), "fbnode_far"))
    assert res and {v for k, v in res.items() if "control" not in k} == {"detected"}
    assert all(v != "detected" for k, v in res.items() if "control" in k)


def test_cin_far_skips_when_the_baseline_is_already_out_of_order() -> None:
    res = run_kind(build(cap_order_ok=False), "cin_far")
    assert res and {v for _, v in res} == {"skipped"}


def test_skips_without_intent() -> None:
    ctx = build()
    ctx.intent = {}
    for kind in ("cin_far", "fbnode_far"):
        assert {v for _, v in run_kind(ctx, kind)} == {"skipped"}
