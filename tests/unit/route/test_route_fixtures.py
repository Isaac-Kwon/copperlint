"""Fixtures with their copper removed, routed twice and with the footprints in another file order: the same
items with the same ids."""

from __future__ import annotations

from pathlib import Path

import pytest
from wire_support import strip_copper

from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import _top_level  # pyright: ignore[reportPrivateUsage]
from copperlint.pipeline import _board_provider  # pyright: ignore[reportPrivateUsage]
from copperlint.solver.route import RouteOptions, RouteResult, route_board
from copperlint.wiring import build_rules

ROOT = Path(__file__).resolve().parents[3]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))


def reversed_footprints(text: str) -> str:
    spans = sorted((n.start, n.end) for n in _top_level(text, frozenset({"footprint"})))
    blocks = [text[a:b] for a, b in spans]
    out: list[str] = []
    pos = 0
    for (a, b), block in zip(spans, reversed(blocks), strict=True):
        out += [text[pos:a], block]
        pos = b
    return "".join([*out, text[pos:]])


def route(path: Path, text: str) -> RouteResult:
    read = parse_board(text)
    facts = _board_provider(text, read, None)(read.static, read.placement, read.routing, {})
    rules = build_rules(path, text, read.static, read.routing, {})
    # bounded: the test is about equal results, not completion
    options = RouteOptions(iterations=2, budget=300_000)
    return route_board(read.static, read.placement, read.routing, {}, {}, facts, rules, options)


@pytest.mark.parametrize("board", BOARDS, ids=lambda b: b.stem)
def test_same_result_twice_and_with_permuted_footprints(board: Path) -> None:
    text = strip_copper(board.read_bytes().decode("utf-8"))
    first = route(board, text)
    assert route(board, text) == first
    other = reversed_footprints(text)
    assert other != text
    assert route(board, other) == first
    for net in first.nets:
        assert all(u.reason for u in net.unrouted)
