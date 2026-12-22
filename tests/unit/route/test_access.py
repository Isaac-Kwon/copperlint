"""Pin access: every pad of a fine pitch part gets an access, and the routing is repeatable."""

from __future__ import annotations

from typing import Any

import pytest
from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect

from copperlint.copper.values import PadRef
from copperlint.solver.route import RouteOptions, RouteResult, commit, route_board
from copperlint.solver.route.tree import Access
from copperlint.solver.wire import WireRules


def _qfn32() -> PartSpec:
    """0.5 mm pitch QFN, 8 pads a side, pads 0.25 x 0.8 mm; pad ``i`` is on net ``Q<i>``."""
    pads: list[PadSpec] = []
    n = 0
    for side in range(4):
        for k in range(8):
            off = (k - 3.5) * 0.5
            n += 1
            at = [(off, -2.4), (2.4, off), (-off, 2.4), (-2.4, -off)][side]
            size = (0.25, 0.8) if side in (0, 2) else (0.8, 0.25)
            pads.append(PadSpec(str(n), at, f"Q{n}", size))
    return PartSpec("U1", pads, at=(20.0, 15.0))


def _usbc24() -> PartSpec:
    """Two rows of 12 pads, 0.5 mm pitch, 0.3 x 1.0 mm; pad ``i`` is on net ``C<i>``."""
    pads = [
        PadSpec(str(row * 12 + k + 1), ((k - 5.5) * 0.5, row * 1.6), f"C{row * 12 + k + 1}", (0.3, 1.0))
        for row in range(2)
        for k in range(12)
    ]
    return PartSpec("J1", pads, at=(20.0, 40.0))


def _board() -> BoardSpec:
    parts = [_qfn32(), _usbc24()]
    for i in range(32):  # a one-pad part for each QFN net, in a ring around it
        x = 8.0 + 24.0 * (i % 8) / 7
        y = 4.0 if i < 16 else 27.0
        if i % 16 >= 8:
            x += 1.5
        parts.append(PartSpec(f"R{i}", [PadSpec("1", (0, 0), f"Q{i + 1}")], at=(x, y + 0.9 * (i % 2))))
    for i in range(24):
        parts.append(
            PartSpec(f"T{i}", [PadSpec("1", (0, 0), f"C{i + 1}")], at=(8.0 + i * 1.2, 50.0 + (i % 2) * 1.2))
        )
    return BoardSpec(parts=parts, outline=rect(0, 0, 40, 58))


def _route() -> RouteResult:
    static, pl, rt = _board().build()
    return route_board(
        static, pl, rt, {}, {}, {"nets": []}, WireRules(), RouteOptions(iterations=2, budget=2_000_000)
    )


def test_every_fine_pitch_pad_has_an_access_before_any_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    """With nothing banned yet (the first pass, with the reservation done), no pad of the QFN or the USB-C
    connector is left without an access cell."""
    orig = commit.access_points
    seen: set[PadRef] = set()
    lost: list[tuple[PadRef, str]] = []

    def spy(*args: Any) -> tuple[list[Access], str]:
        out, why = orig(*args)
        if not args[-1]:  # nothing banned
            (seen if out else set()).add(args[6].ref)
            if not out:
                lost.append((args[6].ref, why))
        return out, why

    monkeypatch.setattr(commit, "access_points", spy)
    res = _route()
    assert lost == []
    assert len(seen) >= 56  # 32 QFN pads + 24 connector pads, at least
    assert len(res.tracks) > 0


def test_same_input_gives_the_same_routing() -> None:
    assert _route() == _route()
