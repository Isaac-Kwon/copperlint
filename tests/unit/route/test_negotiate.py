"""Two nets that cross resolve: both are routed and no cell stays over-used."""

from __future__ import annotations

from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect

from copperlint.solver.route import route_board
from copperlint.solver.wire import WireRules


def test_two_crossing_nets_resolve() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "A")], at=(2, 5)),
            PartSpec("R2", [PadSpec("1", (0, 0), "A")], at=(8, 5)),
            PartSpec("R3", [PadSpec("1", (0, 0), "B")], at=(5, 2)),
            PartSpec("R4", [PadSpec("1", (0, 0), "B")], at=(5, 8)),
        ],
        outline=rect(0, 0, 10, 10),
    )
    static, pl, rt = spec.build()
    res = route_board(static, pl, rt, {}, {}, {"nets": []}, WireRules())
    assert [n.status for n in res.nets] == ["routed", "routed"]
    assert res.overused_final == 0


def test_route_is_repeatable_with_the_search_window_and_ripup() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec(f"R{i}", [PadSpec("1", (0, 0), name)], at=at)
            for i, (name, at) in enumerate(
                [("A", (1, 1)), ("A", (9, 9)), ("B", (1, 9)), ("B", (9, 1)), ("C", (5, 1)), ("C", (5, 9))]
            )
        ],
        outline=rect(0, 0, 10, 10),
    )
    static, pl, rt = spec.build()
    one = route_board(static, pl, rt, {}, {}, {"nets": []}, WireRules())
    two = route_board(static, pl, rt, {}, {}, {"nets": []}, WireRules())
    assert one == two
    assert all(n.status == "routed" for n in one.nets)
