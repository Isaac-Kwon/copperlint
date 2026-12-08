"""PART-AD: a boundary tolerance per part, a per-part exemption, and the source the report names."""

from __future__ import annotations

from typing import Any

import pytest
from limits_support import source
from soft_board_builder import MM, Part, build, check_deltas, move_of, run
from test_part_ad import RULE, boundary_board, by_kind, entry, square

PROV = {"by": "human"}


def limit(param: str, value: object, on: dict[str, Any], id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "PART-AD", "param": param, "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def boundary(x_nm: int, *limits: dict[str, Any]) -> list[Any]:
    static, pl, intent = boundary_board(x_nm)
    return by_kind(run(RULE, static, pl, intent={**intent, "limits": list(limits)})[0], "boundary:")


X_OFF = 8 * MM - 500_000  # 1.5 mm from the boundary: over the default 1 mm


def test_a_looser_tolerance_for_one_part_removes_the_finding() -> None:
    assert len(boundary(X_OFF)) == 1
    assert boundary(X_OFF, limit("boundary_tol_mm", 2.0, {"part": "B1"})) == []


def test_a_tighter_tolerance_adds_a_finding_and_names_its_entry() -> None:
    x = 8 * MM  # exactly 1 mm: clean by default
    assert boundary(x) == []
    (v,) = boundary(x, limit("boundary_tol_mm", 0.5, {"part": "B1"}))
    assert v.limit == 500_000 and v.cost == pytest.approx(1.0)
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "boundary_tol_mm")


def test_the_strictest_tolerance_wins() -> None:
    two = [limit("boundary_tol_mm", 2.0, {"part": "B1"}), limit("boundary_tol_mm", 1.2, {"part": "B1"}, "L2")]
    (v,) = boundary(X_OFF, *two)
    assert v.limit == 1_200_000 and v.limit_ref is not None and v.limit_ref.entry == "limits/L2"


def test_the_default_layer_is_reported() -> None:
    (v,) = boundary(X_OFF)
    assert source(v)["param"] == "boundary_tol_mm"
    assert v.limit_ref is not None and v.limit_ref.layer in ("default", "ruleset")


def test_an_exempt_part_does_not_intrude() -> None:
    static, pl, _ = build(
        [
            Part("A1", [("1", 0, 0, "A")], at=(5 * MM, 5 * MM)),
            Part("D1", [("1", 0, 0, "D")], at=(15 * MM, 5 * MM)),
            Part("X1", [("1", 0, 0, "X")], at=(3 * MM, 3 * MM)),  # a digital part inside the analog region
        ]
    )
    intent = {
        "partitions": [
            entry("ANA", "analog", ["A1"], region=square(0, 0, 10, 10)),
            entry("DIG", "digital", ["D1", "X1"], region=square(10, 0, 20, 10)),
        ]
    }
    assert [v.refs for v in by_kind(run(RULE, static, pl, intent=intent)[0], "intruder:")] == [("X1",)]
    for part, left in (("X1", 0), ("D1", 1)):
        exempt = {**intent, "limits": [limit("exempt", True, {"part": part})]}
        assert len(by_kind(run(RULE, static, pl, intent=exempt)[0], "intruder:")) == left


def test_delta_cost_follows_per_part_tolerances() -> None:
    static, pl, intent = boundary_board(X_OFF)
    intent = {**intent, "limits": [limit("boundary_tol_mm", 0.4, {"part": "B1"})]}
    moves = [move_of(pl, 2, x=X_OFF + d) for d in (200_000, -300_000, 1_000_000, -1_500_000)]
    check_deltas(RULE, static, pl, moves, intent=intent)
