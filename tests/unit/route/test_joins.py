"""Pad joins and the tombstone guard: exposed pads are solid, only approved entries make a solid join, and a
thin track next to a thermal relief is widened or the spokes narrowed."""

from __future__ import annotations

from typing import Any

from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect

from copperlint.core.model import BoardStatic, Placement, Routing, Track
from copperlint.solver.pour import PourZone
from copperlint.solver.route.joins import JoinPlan, plan_joins
from copperlint.solver.wire import WireRules

OUTLINE = ((0, 0), (20_000_000, 0), (20_000_000, 20_000_000), (0, 20_000_000))


def _zone(spoke: int = 250_000) -> PourZone:
    name = "copperlint:pour:GND:F.Cu"
    return PourZone(name, "GND", "F.Cu", OUTLINE, 0, 200_000, 250_000, 200_000, spoke, "u")


def _board(*parts: PartSpec) -> tuple[BoardStatic, Placement, Routing]:
    return BoardSpec(parts=list(parts), outline=rect(0, 0, 20, 20)).build()


def _plan(
    board: tuple[BoardStatic, Placement, Routing],
    intent: dict[str, Any] | None = None,
    facts: dict[str, Any] | None = None,
    include_proposed: bool = False,
) -> JoinPlan:
    static, placement, routing = board
    return plan_joins(
        static, placement, routing, intent or {}, {}, facts or {}, WireRules(),
        [_zone()], [], [], {"GND"}, include_proposed,
    )  # fmt: skip


def _entry(status: str, join: str) -> dict[str, Any]:
    return {
        "routing": [
            {
                "id": "r",
                "status": status,
                "scope": {"nets": "all"},
                "joins": [{"pad": "R1.1", "join": join, "reason": "test"}],
            }
        ]
    }


def test_default_is_thermal_and_writes_no_rule() -> None:
    plan = _plan(_board(PartSpec("R1", [PadSpec("1", (0, 0), "GND")], at=(5, 5))))
    assert [(j.join, j.source) for j in plan.joins] == [("thermal", "default")]
    assert plan.rules == ""


def test_exposed_pad_is_solid() -> None:
    plan = _plan(_board(PartSpec("U1", [PadSpec("EP", (0, 0), "GND", size=(3, 3))], at=(5, 5))))
    assert [(j.join, j.source) for j in plan.joins] == [("solid", "exposed_pad")]
    assert "zone_connection solid" in plan.rules and "min_resolved_spokes 2" in plan.rules


def test_only_an_approved_entry_makes_a_solid_join() -> None:
    board = _board(PartSpec("R1", [PadSpec("1", (0, 0), "GND")], at=(5, 5)))
    approved = _plan(board, _entry("approved", "solid"))
    assert [(j.join, j.source) for j in approved.joins] == [("solid", "intent:r")]
    proposed = _plan(board, _entry("proposed", "solid"), include_proposed=True)
    assert [j.join for j in proposed.joins] == ["thermal"]
    assert any("only proposed" in n for n in proposed.notes)


def test_a_pad_off_the_pour_layer_joins_by_track() -> None:
    plan = _plan(_board(PartSpec("R1", [PadSpec("1", (0, 0), "GND", layers=("B.Cu",))], at=(5, 5))))
    assert [j.join for j in plan.joins] == ["trace"]


def test_a_thin_track_next_to_a_thermal_relief_is_guarded() -> None:
    static, placement, _ = _board(
        PartSpec(
            "C1",
            [
                PadSpec("1", (0, 0), "GND", size=(0.5, 0.6)),
                PadSpec("2", (1.0, 0), "SIG", size=(0.5, 0.6)),
            ],
            at=(5, 5),
        )
    )
    thin = Track((6_000_000, 5_000_000), (9_000_000, 5_000_000), 100_000, "F.Cu", "SIG", "t")
    facts = {"components": [{"id": static.footprints[0].key, "package_class": "chip_0402"}]}
    plan = plan_joins(
        static, placement, Routing((), (), (), ()), {}, {}, facts, WireRules(),
        [_zone()], [thin], [], {"GND"},
    )  # fmt: skip
    (guard,) = plan.guards
    assert guard.action == "widen" and guard.width is not None
    assert max(t.width for t in plan.tracks) == guard.width
    assert min(t.width for t in plan.tracks) == thin.width
