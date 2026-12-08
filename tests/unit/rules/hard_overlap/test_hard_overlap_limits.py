"""HARD-OVERLAP: exemptions and penetration limits per pair and per part."""

from __future__ import annotations

from typing import Any

import pytest
from hard_boards import MM, Part, build, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.hard_overlap import HardOverlap

RULE = HardOverlap()
PROV = {"by": "human"}


def limit(param: str, value: Any, on: dict[str, Any], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "HARD-OVERLAP", "param": param, "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def three(depth: int = MM // 2) -> Any:
    """A overlaps B by ``depth`` and A overlaps C by the same; B and C are apart."""
    return build(
        [
            Part("A", 2 * MM, 2 * MM, 0, 0),
            Part("B", 2 * MM, 2 * MM, 2 * MM - depth, 0),
            Part("C", 2 * MM, 2 * MM, -(2 * MM - depth), 0),
        ]
    )


def refs(vs: list[Any]) -> list[tuple[str, ...]]:
    return sorted(tuple(sorted(v.refs)) for v in vs)


@pytest.mark.parametrize("on", [{"pair": ["A", "B"]}, {"pair": ["B", "A"]}])
def test_an_exempt_pair_drops_that_pair_only(on: dict[str, Any]) -> None:
    static, placement, _ = three()
    assert refs(run(RULE, static, placement)[0]) == [("A", "B"), ("A", "C")]
    vs, ctx = run(RULE, static, placement, {"limits": [limit("exempt", True, on)]})
    assert refs(vs) == [("A", "C")]
    assert any(row[:3] == ("limits/L1", "HARD-OVERLAP", "exempt") for row in ctx.used)


def test_a_part_level_exemption_drops_every_pair_with_that_part_and_nothing_else() -> None:
    static, placement, _ = three()
    vs, _ = run(RULE, static, placement, {"limits": [limit("exempt", True, {"part": "A"})]})
    assert vs == []
    only_b = {"limits": [limit("exempt", True, {"part": "B"})]}
    assert refs(run(RULE, static, placement, only_b)[0]) == [("A", "C")]


def test_a_value_of_false_exempts_nothing() -> None:
    static, placement, _ = three()
    vs, _ = run(RULE, static, placement, {"limits": [limit("exempt", False, {"part": "A"})]})
    assert len(vs) == 2


def test_a_penetration_limit_per_pair_and_per_part() -> None:
    static, placement, _ = three(MM // 2)
    deep = {"limits": [limit("min_penetration_mm", 0.6, {"pair": ["A", "B"]})]}  # overlap is 0.5 mm deep
    vs, _ = run(RULE, static, placement, deep)
    assert refs(vs) == [("A", "C")]
    vs, _ = run(RULE, static, placement, {"limits": [limit("min_penetration_mm", 0.6, {"part": "A"})]})
    assert vs == []
    shallow = {"limits": [limit("min_penetration_mm", 0.1, {"part": "C"})]}
    assert len(run(RULE, static, placement, shallow)[0]) == 2  # 0.5 mm is deeper than 0.1 mm


def test_every_overlap_names_the_penetration_limit_it_was_judged_by() -> None:
    static, placement, _ = three(MM // 2)
    vs, _ = run(RULE, static, placement, {"limits": [limit("min_penetration_mm", 0.1, {"pair": ["A", "B"]})]})
    by_pair = {tuple(sorted(v.refs)): v.limit_ref for v in vs}
    ab, ac = by_pair[("A", "B")], by_pair[("A", "C")]
    assert ab is not None and (ab.layer, ab.entry, ab.param) == (
        "instance",
        "limits/L1",
        "min_penetration_mm",
    )
    assert (
        ac is not None and ac.layer == "ruleset"
    )  # the test fixture passes the first limit as a board value


def test_the_removed_pair_list_parameter_is_gone() -> None:
    assert "exempt_pairs" not in RULE.params
    assert RULE.params["exempt"].board is False
