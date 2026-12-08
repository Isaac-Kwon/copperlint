"""DIFF-POLARITY: P stays P through series parts; deliberate inversion is a per-net limit."""

from __future__ import annotations

from typing import Any

from routed_path_support import BoardSpec, PadSpec, PartSpec, facts_of, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.diff_polarity import DiffPolarity
from copperlint.rules.registry import REGISTRY

RULE = DiffPolarity()
PROV = {"by": "human"}


def board(cross: bool = False, caps: bool = True) -> tuple[Any, Any, Any]:
    """Connector pair TX_P / TX_N, AC caps C1 / C2, receiver pair RX_P / RX_N (crossed when ``cross``)."""
    rp, rn = ("RX_N", "RX_P") if cross else ("RX_P", "RX_N")
    parts = [
        PartSpec("J1", [PadSpec("1", (0, 0), "TX_P"), PadSpec("2", (0, 1), "TX_N")], at=(0, 0)),
        PartSpec("C1", [PadSpec("1", (0, 0), "TX_P"), PadSpec("2", (1, 0), rp)], at=(5, 0)),
        PartSpec("C2", [PadSpec("1", (0, 0), "TX_N"), PadSpec("2", (1, 0), rn)], at=(5, 2)),
        PartSpec("U1", [PadSpec("1", (0, 0), "RX_P"), PadSpec("2", (0, 1), "RX_N")], at=(10, 0)),
    ]
    if not caps:
        parts = [parts[0], parts[3]]
    return BoardSpec(parts=parts).build()


def facts(model: tuple[Any, Any, Any]) -> dict[str, Any]:
    return facts_of(model[0], candidates=[("TX_P", "TX_N"), ("RX_P", "RX_N")])


def test_registered_netlist_rule() -> None:
    r = REGISTRY.get("DIFF-POLARITY")
    assert r.tier == "SOFT" and not getattr(r, "holds_routing", False)


def test_straight_link_is_clean_and_judged() -> None:
    m = board()
    vs, ctx = run(RULE, m, facts=facts(m))
    assert vs == [] and ctx.not_applicable_reason is None


def test_crossed_link_fires_once_with_both_caps() -> None:
    m = board(cross=True)
    (v,) = run(RULE, m, facts=facts(m))[0]
    assert v.refs == ("C1", "C2") and v.unit == "count"
    assert v.extra["far_p"] == "RX_N" and v.extra["far_n"] == "RX_P"
    assert "inverts polarity" in RULE.hint(v)


def test_allow_inversion_limit_silences_it() -> None:
    m = board(cross=True)
    lim = {
        "id": "L1", "rule": "DIFF-POLARITY", "param": "allow_inversion", "value": True,
        "on": {"net": "RX_P"}, "provenance": PROV, "status": "approved",
    }  # fmt: skip
    vs, _ = run(RULE, m, facts=facts(m), intent={"limits": [lim]})
    assert vs == []


def test_intent_pairs_work_without_candidates() -> None:
    m = board(cross=True)
    intent = {
        "diff_pairs": [
            {"id": "a", "p": "TX_P", "n": "TX_N", "status": "approved", "provenance": PROV},
            {"id": "b", "p": "RX_P", "n": "RX_N", "status": "approved", "provenance": PROV},
        ]
    }
    vs, _ = run(RULE, m, facts=facts_of(m[0]), intent=intent)
    assert len(vs) == 1


def test_no_series_link_is_not_applicable() -> None:
    m = board(caps=False)
    vs, ctx = run(RULE, m, facts=facts(m))
    assert vs == [] and ctx.not_applicable_reason


def test_a_single_leg_does_not_decide() -> None:
    """Only the positive net has a series part: nothing links the pairs."""
    spec = BoardSpec(
        parts=[
            PartSpec("J1", [PadSpec("1", (0, 0), "TX_P"), PadSpec("2", (0, 1), "TX_N")], at=(0, 0)),
            PartSpec("C1", [PadSpec("1", (0, 0), "TX_P"), PadSpec("2", (1, 0), "RX_N")], at=(5, 0)),
            PartSpec("U1", [PadSpec("1", (0, 0), "RX_P"), PadSpec("2", (0, 1), "RX_N")], at=(10, 0)),
        ]
    ).build()
    assert run(RULE, spec, facts=facts(spec))[0] == []


def test_ic_pins_with_two_pad_ic_are_not_series_parts() -> None:
    """A two-pad part whose reference is not R / C / L / FB does not link pairs."""
    spec = BoardSpec(
        parts=[
            PartSpec("J1", [PadSpec("1", (0, 0), "TX_P"), PadSpec("2", (0, 1), "TX_N")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "TX_P"), PadSpec("2", (1, 0), "RX_N")], at=(5, 0)),
            PartSpec("U3", [PadSpec("1", (0, 0), "TX_N"), PadSpec("2", (1, 0), "RX_P")], at=(5, 2)),
            PartSpec("U1", [PadSpec("1", (0, 0), "RX_P"), PadSpec("2", (0, 1), "RX_N")], at=(10, 0)),
        ]
    ).build()
    assert run(RULE, spec, facts=facts(spec))[0] == []
