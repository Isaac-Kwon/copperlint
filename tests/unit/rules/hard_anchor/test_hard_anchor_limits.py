"""HARD-ANCHOR reads its tolerances through the limit API, per part."""

from __future__ import annotations

from typing import Any

import pytest
from hard_boards import MM, Part, build, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.hard_anchor import HardAnchor

RULE = HardAnchor()
ANCHOR = {"id": "AN", "component": "A", "at_mm": [5.0, 5.0], "rot_deg": 90, "status": "approved"}
PROV = {"by": "human"}


def intent(*limits: dict[str, Any], anchor: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"anchors": [anchor or ANCHOR], "limits": list(limits)}


def limit(param: str, value: float, on: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": "L1", "rule": "HARD-ANCHOR", "param": param, "value": value, "on": on or {"part": "A"},
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def board(off: int, rot: int = 90_000) -> tuple[Any, Any, Any]:
    return build([Part("A", MM, MM, 5 * MM + off, 5 * MM, rot=rot)])


def checks(vs: list[Any]) -> list[str]:
    return sorted(v.discriminator for v in vs)


def test_a_looser_position_tolerance_removes_the_violation() -> None:
    static, placement, _ = board(80_000)
    vs, _ = run(RULE, static, placement, intent())
    assert checks(vs) == ["AN/pos"] and vs[0].limit == 50_000
    vs, _ = run(RULE, static, placement, intent(limit("tolerance_mm", 0.1)))
    assert vs == []


def test_a_tighter_position_tolerance_adds_one_and_names_its_entry() -> None:
    static, placement, _ = board(30_000)
    assert run(RULE, static, placement, intent())[0] == []
    (v,), _ = run(RULE, static, placement, intent(limit("tolerance_mm", 0.02)))
    assert v.limit == 20_000
    ref = v.limit_ref
    assert ref is not None and (ref.layer, ref.entry, ref.param) == ("instance", "limits/L1", "tolerance_mm")
    assert ref.key is not None and ref.key.kind == "part"


def test_a_rotation_tolerance_per_part() -> None:
    static, placement, _ = board(0, rot=90_500)
    vs, _ = run(RULE, static, placement, intent())
    assert checks(vs) == ["AN/rot"]
    assert run(RULE, static, placement, intent(limit("rot_tol_mdeg", 600)))[0] == []
    ref = run(RULE, static, placement, intent(limit("rot_tol_mdeg", 100)))[0][0].limit_ref
    assert ref is not None and ref.param == "rot_tol_mdeg" and ref.layer == "instance"


def test_the_anchors_own_tolerance_is_an_instance_value() -> None:
    static, placement, _ = board(80_000)
    (v,), _ = run(RULE, static, placement, intent(anchor={**ANCHOR, "tolerance_mm": 0.01}))
    ref = v.limit_ref
    assert v.limit == 10_000 and ref is not None and (ref.layer, ref.entry) == ("instance", "anchors/AN")
    assert run(RULE, static, placement, intent(anchor={**ANCHOR, "tolerance_mm": 0.2}))[0] == []


def test_the_strictest_of_two_statements_on_one_part_wins() -> None:
    static, placement, _ = board(30_000)
    two = intent(limit("tolerance_mm", 0.2), {**limit("tolerance_mm", 0.02), "id": "L2"})
    (v,), _ = run(RULE, static, placement, two)
    assert v.limit == 20_000 and v.limit_ref is not None and v.limit_ref.entry == "limits/L2"


def test_a_side_check_has_no_tolerance_to_report() -> None:
    static, placement, _ = board(0)
    anchor = {**ANCHOR, "side": "bottom"}
    (v,), _ = run(RULE, static, placement, intent(anchor=anchor))
    assert v.discriminator == "AN/side" and v.limit_ref is None


@pytest.mark.parametrize("on", [{"part": "B"}, {"net": "N"}])
def test_values_for_other_parts_change_nothing(on: dict[str, Any]) -> None:
    static, placement, _ = board(80_000)
    vs, _ = run(RULE, static, placement, intent(limit("tolerance_mm", 1.0, on)))
    assert checks(vs) == ["AN/pos"]
