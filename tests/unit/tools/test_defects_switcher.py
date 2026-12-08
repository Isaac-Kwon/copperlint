"""Switcher defect generators on a small synthetic buck stage with approved intent."""
# ruff: noqa: E501

from __future__ import annotations

from board_support import board, part

from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset
from copperlint.tools import defects as D


def seg(x0: float, y0: float, x1: float, y1: float, net: str, layer: str = "F.Cu") -> str:
    return f'(segment (start {x0} {y0}) (end {x1} {y1}) (width 0.2) (layer "{layer}") (net "{net}") (uuid "s{x0}{y0}{net}"))\n'


def build() -> D.BoardCtx:
    text = board(
        part("U1", 10, 10, [("1", "SW", "/SW"), ("2", "VIN", "+12V"), ("3", "GND", "GND")], value="REG"),
        part("L1", 24, 10, [("1", "", "/SW"), ("2", "", "+3V3")], value="4.7u", lib="Inductor_SMD:L_1210"),
        part("K1", 10, 30, [("1", "", "/AIN")], value="Conn"),
        part("K2", 40, 30, [("1", "", "/AIN")], value="Conn"),
        seg(10, 10, 24, 10, "/SW"),
        seg(10, 30, 40, 30, "/AIN"),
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
                "sensitive_nets": ["/AIN"],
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


def test_victim_near_fires_and_control_is_quiet() -> None:
    res = dict(run_kind(build(), "sw_victim_near"))
    assert {v for k, v in res.items() if "control" not in k} == {"detected"}
    assert all(v != "detected" for k, v in res.items() if "control" in k)


def test_victim_under_fires_and_control_is_quiet() -> None:
    res = dict(run_kind(build(), "sw_victim_under"))
    assert {v for k, v in res.items() if "control" not in k} == {"detected"}
    assert all(v != "detected" for k, v in res.items() if "control" in k)


def test_no_regulators_means_skips_with_a_reason() -> None:
    ctx = build()
    ctx.intent = {}  # type: ignore[misc]
    assert {v for _, v in run_kind(ctx, "sw_victim_near")} == {"skipped"}
