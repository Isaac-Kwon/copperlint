from __future__ import annotations

from typing import Any

from prox_support import MM, Board, build, facts, pad, part

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin.psu_an_filter import PsuAnFilter
from copperlint.rules.registry import REGISTRY

RULE = PsuAnFilter()


def filt(**extra: Any) -> dict[str, Any]:
    e = {"id": "P1", "kind": "psu_filter", "element": "FB1", "raw_net": "VRAW", "clean_net": "VCLEAN",
         "loads": ["U1.1"], "status": "approved", "provenance": {"source": "test"}, **extra}  # fmt: skip
    return {"filters": [e]}


def board(
    load_net: str = "VCLEAN",
    bypass: bool = False,
    clean_cap: bool = True,
    fb: tuple[str, str] = ("VRAW", "VCLEAN"),
) -> Board:
    parts = [
        (part(1, "U1", [pad("1", load_net), pad("2", "GND")]), (0, 0, 0, 0)),
        (part(2, "FB1", [pad("1", fb[0]), pad("2", fb[1])]), (5 * MM, 0, 0, 0)),
        (part(3, "R9", [pad("1", "VRAW"), pad("2", "VRAW" if not bypass else "VCLEAN")]), (9 * MM, 0, 0, 0)),
    ]
    if clean_cap:
        parts.append((part(4, "C1", [pad("1", "VCLEAN"), pad("2", "GND")]), (2 * MM, 3 * MM, 0, 0)))
    else:
        parts.append((part(4, "C1", [pad("1", "VRAW"), pad("2", "GND")]), (2 * MM, 3 * MM, 0, 0)))
    return build(parts)


def run(b: Board, intent: dict[str, Any]) -> tuple[list[Any], RuleContext]:
    c = RuleContext(RULE.id, 3.0, {}, facts=facts())
    return RULE.violations(b.static, b.placement, b.routing, intent, c), c


def got(vs: list[Any]) -> set[str]:
    return {str(v.extra["check"]) for v in vs}


def test_registered() -> None:
    assert REGISTRY.get("PSU-AN-FILTER").needs == frozenset()


def test_a_proper_filter_is_clean_and_counted() -> None:
    b = board()
    vs, c = run(b, filt())
    assert vs == []
    assert RULE.instance_counts(b.static, b.placement, b.routing, filt(), c, vs)[0] == 5


def test_load_on_the_raw_side() -> None:
    vs, _ = run(board(load_net="VRAW"), filt())
    assert got(vs) == {"load_side"} and vs[0].extra["pin"] == "U1.1"


def test_bypass_by_a_second_part_but_not_by_a_capacitor() -> None:
    vs, _ = run(board(bypass=True), filt())
    assert got(vs) == {"bypass"} and vs[0].refs == ("R9",)


def test_element_not_bridging_and_no_clean_capacitor() -> None:
    assert "element" in got(run(board(fb=("VRAW", "VRAW")), filt())[0])
    assert got(run(board(clean_cap=False), filt())[0]) == {"clean_cap"}


def test_same_net_means_no_filter() -> None:
    assert got(run(board(), filt(clean_net="VRAW"))[0]) == {"same_net"}


def test_missing_net_is_unknown_and_other_kinds_are_ignored() -> None:
    vs, c = run(board(), filt(clean_net="NOPE"))
    assert vs == [] and c.unknowns
    other = {"filters": [{"id": "F1", "kind": "adc_input_rc", "components": ["R9"], "target": "U1.1",
                          "status": "approved", "provenance": {"source": "test"}}]}  # fmt: skip
    assert run(board(), other)[1].not_applicable_reason is not None
