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


def _starved_report(x: float, y: float) -> dict[str, Any]:
    return {"violations": [{"type": "starved_thermal", "items": [{"uuid": "z", "pos": {"x": x, "y": y}}]}]}


def test_a_starved_pad_gets_a_track_to_the_nearest_same_net_pad() -> None:
    from copperlint.copper import CopperModel
    from copperlint.solver.route.joins import starved_pads, starved_tracks

    static, placement, routing = _board(
        PartSpec("R1", [PadSpec("1", (0, 0), "GND")], at=(5, 5)),
        PartSpec("R2", [PadSpec("1", (0, 0), "GND")], at=(9, 5)),
        PartSpec("R3", [PadSpec("1", (0, 0), "GND")], at=(5, 12)),
    )
    ox, oy = static.origin
    model = CopperModel(static, placement, routing)
    pads = starved_pads(
        model, _starved_report((5_000_000 + ox) / 1e6, (5_000_000 + oy) / 1e6), static.origin, ["GND"]
    )
    assert [static.footprints[p.fp].ref for p in pads] == ["R1"]
    tracks, left = starved_tracks(static, placement, routing, WireRules(), pads)
    assert left == [] and tracks
    assert {t.net for t in tracks} == {"GND"} and tracks[0].start == (5_000_000, 5_000_000)
    assert tracks[-1].end == (9_000_000, 5_000_000)
    again, _ = starved_tracks(static, placement, routing, WireRules(), pads)
    assert again == tracks  # deterministic


def test_a_starved_pad_no_track_reaches_is_named() -> None:
    from copperlint.solver.route.joins import starved_tracks

    static, placement, routing = _board(PartSpec("R1", [PadSpec("1", (0, 0), "GND")], at=(5, 5)))
    from copperlint.copper import CopperModel

    ref = CopperModel(static, placement, routing).net_pads("GND")[0]
    tracks, left = starved_tracks(static, placement, routing, WireRules(), [ref])
    assert tracks == [] and left == ["R1.1"]


def test_the_tombstone_check_on_the_final_copper_records_an_unfixed_part() -> None:
    from types import SimpleNamespace

    from copperlint.routing import _tombstone_after  # pyright: ignore[reportPrivateUsage]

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
    # the repair pass added a wide track on one side and a thin one on the other
    wide = Track((5_000_000, 5_000_000), (5_000_000, 9_000_000), 1_000_000, "F.Cu", "GND", "w")
    thin = Track((6_000_000, 5_000_000), (9_000_000, 5_000_000), 100_000, "F.Cu", "SIG", "t")
    routing = Routing((wide, thin), (), (), ())
    facts = {"components": [{"id": static.footprints[0].key, "package_class": "chip_0402"}]}
    read = SimpleNamespace(static=static, placement=placement, routing=routing)
    guarded: list[dict[str, Any]] = []
    notes: list[str] = []
    after = _tombstone_after(read, {}, {}, facts, (), guarded, notes)
    assert [a["ref"] for a in after] == ["C1"]
    assert guarded and guarded[0]["action"] == "unresolved" and notes


def test_a_pad_the_pour_left_apart_gets_a_via_beside_it() -> None:
    from copperlint.copper import CopperModel
    from copperlint.solver.route.joins import via_joins

    static, placement, routing = _board(PartSpec("R1", [PadSpec("1", (0, 0), "GND")], at=(5, 5)))
    ref = CopperModel(static, placement, routing).net_pads("GND")[0]
    sizes = {"GND": (600_000, 300_000)}
    tracks, vias, left = via_joins(static, placement, routing, WireRules(), [ref], sizes)
    assert left == [] and len(vias) == 1 and len(tracks) == 1
    assert tracks[0].start == (5_000_000, 5_000_000) and tracks[0].end == vias[0].at
    assert via_joins(static, placement, routing, WireRules(), [ref], sizes) == (tracks, vias, left)
    assert via_joins(static, placement, routing, WireRules(), [ref], {})[2] == ["R1.1"]
