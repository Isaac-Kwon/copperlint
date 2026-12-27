"""EDGE-EXIT: the shut outer row of a header at the edge, its exemptions, delta == full, and a flood fill."""

from __future__ import annotations

import dataclasses
import random
from collections import deque
from typing import Any

import numpy as np
import pytest
from hard_boards import MM, Part, build, move_of, rect, row, smd_pad, tht_pad
from perturb import Model, check_invariants
from soft_board_builder import check_deltas

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import BoardStatic, Outline, Pad, Placement
from copperlint.pipeline import default_ruleset
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.edge_exit import EdgeExit

RULE = EdgeExit()
W, H = 30 * MM, 20 * MM
BOARD = Outline(rect(0, 0, W, H))
PITCH = 1_270_000
SHUT = 1_070_000
"""Copper to edge of the header's outer row: 0.17 mm of room at 0.2 / 0.2 / 0.5 mm."""


def pad(number: str, x: int, y: int, net: str | None = "", d: int = MM) -> Pad:
    return dataclasses.replace(tht_pad(number, x, y, d), net=f"n{number}" if net == "" else net)


def header(cols: int = 5, nets: dict[str, str | None] | None = None) -> tuple[Pad, ...]:
    """Two rows at 1.27 mm, 1 mm pads; pins 1..cols are the row at y = 0, the others the row above it."""
    nets = nets or {}
    out: list[Pad] = []
    for r in range(2):
        for c in range(cols):
            n = str(1 + c + r * cols)
            out.append(pad(n, c * PITCH, r * PITCH, nets.get(n, "")))
    return tuple(out)


def board(
    pads: tuple[Pad, ...], x: int = 10 * MM, gap: int = SHUT, outline: Outline = BOARD, **kw: Any
) -> tuple[BoardStatic, Placement]:
    """The part with its lowest pads ``gap`` above the edge y = 0, and a far part on every net."""
    nets = sorted({p.net for p in pads if p.net is not None})
    far = tuple(
        dataclasses.replace(smd_pad(str(i), i * 600_000, 0), net=n) for i, n in enumerate(nets, start=1)
    )
    part = Part("J1", 8 * MM, 4 * MM, x, gap + MM // 2, pads=pads, **kw)
    static, placement, _ = build([part, Part("U1", x=2 * MM, y=15 * MM, pads=far)], outline)
    return static, placement


def lint(static: BoardStatic, placement: Placement, facts: Any = None, **params: Any) -> dict[str, Violation]:
    ctx = RuleContext(RULE.id, 3.0, {}, facts=facts or {}, params=params)
    return {v.discriminator: v for v in RULE.violations(static, placement, _routing(), {}, ctx)}


def _routing() -> Any:
    return build([], BOARD)[2]


def test_the_outer_row_of_a_header_near_the_edge_is_shut_in() -> None:
    static, placement = board(header())
    got = lint(static, placement)
    assert sorted(got) == ["pin2", "pin3", "pin4"]  # the end pins leave sideways, the inner row upwards
    v = got["pin3"]
    assert (v.measured, v.limit, v.unit, v.nets, v.pins) == (170_000, 200_000, "mm", ("n3",), ("J1.3",))
    assert v.cost == pytest.approx(0.15)
    assert "at least 0.03 mm" in RULE.hint(v)
    assert RULE.fix_actions(v) == []


def test_the_hint_names_the_edge_anchor_that_holds_the_part() -> None:
    static, placement = board(header())
    entry = {"id": "A1", "component": "J1", "edge": "N", "status": "approved"}

    def hint(e: dict[str, Any]) -> str:
        ctx = RuleContext(RULE.id, 3.0, {}, facts={})
        return RULE.hint(RULE.violations(static, placement, _routing(), {"anchors": [e]}, ctx)[0])

    assert "Its anchor A1 holds it there" in hint(entry) and "inset_mm" in hint(entry)
    assert "inset_mm" not in hint({**entry, "status": "proposed"})
    by_place = {k: v for k, v in entry.items() if k != "edge"} | {"at_mm": [10, 1.5]}
    assert "inset_mm" not in hint(by_place)


@pytest.mark.parametrize(("gap", "shut"), [(1_100_000 - 2, True), (1_100_000, False), (3 * MM, False)])
def test_the_limit(gap: int, shut: bool) -> None:
    assert bool(lint(*board(header(), gap=gap))) is shut


def test_parameters_reach_the_rule() -> None:
    static, placement = board(header())
    assert lint(static, placement, min_room_mm=0.17) == {}
    assert lint(static, placement, edge_clearance_mm=0.3) == {}
    assert len(lint(static, placement, track_mm=0.3)) == 3


def test_a_wide_pitch_leaves_between_its_pads() -> None:
    pads = tuple(pad(str(1 + c), c * 2_540_000, 0, d=1_700_000) for c in range(5))
    assert lint(*board(pads)) == {}


def test_pins_that_need_no_track_are_left_out() -> None:
    static, placement = board(header(nets={"2": None, "3": "GND"}))
    assert sorted(lint(static, placement)) == ["pin3", "pin4"]
    planes = tuple(dataclasses.replace(n, plane_net=n.name == "GND") for n in static.nets)
    assert sorted(lint(dataclasses.replace(static, nets=planes), placement)) == ["pin4"]
    facts = {"nets": [{"name": "GND", "plane_net": True}]}
    assert sorted(lint(static, placement, facts=facts)) == ["pin4"]


def test_a_net_with_one_pad_needs_no_way_out() -> None:
    static, placement, _ = build([Part("J1", x=10 * MM, y=SHUT + MM // 2, pads=header())], BOARD)
    assert lint(static, placement) == {}


def test_neighbours_on_the_same_net_are_a_way_out() -> None:
    static, placement = board(header(nets={"2": "a", "3": "a", "8": "a"}))
    assert sorted(lint(static, placement)) == ["pin4"]


def test_a_pin_shut_in_by_its_own_part_is_not_the_edges_fault() -> None:
    pads = tuple(pad(str(1 + c + 3 * r), c * PITCH, r * PITCH) for r in range(3) for c in range(3))
    assert "pin5" not in lint(*board(pads))
    assert "pin2" in lint(*board(pads))


def test_the_bottom_layer_is_a_way_out_for_a_through_pin() -> None:
    smd = tuple(
        dataclasses.replace(smd_pad(p.number, *p.at, MM, MM), net=p.net) if p.number != "3" else p
        for p in header()
    )
    assert sorted(lint(*board(smd))) == ["pin2", "pin4"]


def test_a_cut_out_shuts_a_row_in_as_the_outer_edge_does() -> None:
    hole = rect(8 * MM, 8 * MM, 18 * MM, 10 * MM)
    static, placement = board(header(), gap=10 * MM + SHUT, outline=Outline(BOARD.outer, (hole,)))
    assert sorted(lint(static, placement)) == ["pin2", "pin3", "pin4"]


@pytest.mark.parametrize("side", [0, 1])
def test_delta_equals_full_evaluation(side: int) -> None:
    static, placement = board(header(), side=side)
    i = row(static, "J1")
    x, y = int(placement.x[i]), int(placement.y[i])
    u = row(static, "U1")
    moves = [
        move_of(placement, i, x=x, y=y + 20_000),
        move_of(placement, i, x=x, y=y - 300_000),
        move_of(placement, i, x=W - 1_570_000, y=9 * MM, rot=90_000),
        move_of(placement, i, x=1_570_000, y=9 * MM, rot=270_000),
        move_of(placement, u, x=2 * MM, y=12 * MM),
        move_of(placement, i, x=x, y=y),
    ]
    check_deltas(RULE, static, placement, moves)


def test_instances_are_the_pins_that_need_a_track() -> None:
    static, placement = board(header(nets={"2": None}))
    ctx = RuleContext(RULE.id, 3.0, {})
    found = RULE.violations(static, placement, _routing(), {}, ctx)
    # nine header pins and the nine pads of the far part
    assert RULE.instance_counts(static, placement, _routing(), {}, ctx, found) == (18, len(found))


def test_declared_invariants() -> None:
    static, placement = board(header())
    model: Model = (static, placement, _routing())
    assert check_invariants(model, default_ruleset(), RULE) == []


# --------------------------------------------------------------------------- independent check

CELL = 25_000
LEFT = 8 * MM
"""Left end of the filled window, 11 mm wide, 7 mm up from the edge."""


def _flood(pads: tuple[Pad, ...], at: tuple[int, int], k: int, room: int) -> bool:
    """Can a track centre with ``room`` nm to spare get from pad ``k`` to the open board? By flood fill."""
    half = 100_000 + room / 2
    xs = np.arange(0, 11 * MM, CELL) + CELL / 2
    ys = np.arange(0, 7 * MM, CELL) + CELL / 2
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    free = gy >= 500_000 + half
    for j, p in enumerate(pads):
        d = np.hypot(gx + LEFT - at[0] - p.at[0], gy - at[1] - p.at[1]) - p.size[0] / 2
        if j == k:
            free |= d <= 0
        elif p.net != pads[k].net:
            free &= d >= 200_000 + half
    start = (int((at[0] - LEFT + pads[k].at[0]) // CELL), int((at[1] + pads[k].at[1]) // CELL))
    seen = np.zeros(free.shape, dtype=bool)
    todo = deque([start])
    seen[start] = True
    while todo:
        a, b = todo.popleft()
        if b == free.shape[1] - 1:
            return True
        for c in ((a + 1, b), (a - 1, b), (a, b + 1), (a, b - 1)):
            if 0 <= c[0] < free.shape[0] and 0 <= c[1] < free.shape[1] and free[c] and not seen[c]:
                seen[c] = True
                todo.append(c)
    return False


@pytest.mark.parametrize("seed", range(12))
def test_against_a_flood_fill(seed: int) -> None:
    """Random round pads near the edge: the pin's room is where the flood fill closes, within a few cells."""
    rng = random.Random(seed)
    spots = [(c, r) for c in range(6) for r in range(2) if rng.random() < 0.85]
    pads = tuple(
        pad(str(n), c * PITCH + rng.randrange(-90_000, 90_000), r * PITCH + rng.randrange(0, 120_000), d=MM)
        for n, (c, r) in enumerate(spots, start=1)
    )
    at = (10 * MM, 500_000 + rng.randrange(700_000, 1_150_000))
    static, placement = board(pads, gap=at[1] - 500_000)
    got = lint(static, placement)
    slack = 4 * CELL
    for k, p in enumerate(pads):
        v = got.get(f"pin{p.number}")
        if v is not None:
            assert not _flood(pads, at, k, v.measured + slack), p.number
            if v.measured > slack:
                assert _flood(pads, at, k, v.measured - slack), p.number
        elif _inner_open(pads, at, k):
            assert _flood(pads, at, k, 200_000 - slack), p.number


def _inner_open(pads: tuple[Pad, ...], at: tuple[int, int], k: int) -> bool:
    """The same pads far from every edge leave the pin a way out."""
    return _flood(pads, (at[0], at[1] + 2 * MM), k, 200_000)
