"""The router gives the same result on every committed board with and without the native kernel."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("copperlint_native")

from native_support import both  # noqa: E402  # pyright: ignore[reportMissingImports]
from wire_support import strip_copper  # noqa: E402

from copperlint.io.kicad_file.reader import parse_board  # noqa: E402
from copperlint.pipeline import _board_provider  # noqa: E402  # pyright: ignore[reportPrivateUsage]
from copperlint.solver.route import RouteOptions, RouteResult, route_board  # noqa: E402
from copperlint.wiring import build_rules  # noqa: E402

pytestmark = pytest.mark.native

ROOT = Path(__file__).resolve().parents[2]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))


def route(path: Path) -> RouteResult:
    text = strip_copper(path.read_bytes().decode("utf-8"))
    read = parse_board(text)
    facts = _board_provider(text, read, None)(read.static, read.placement, read.routing, {})
    rules = build_rules(path, text, read.static, read.routing, {})
    # bounded: the test is about equal results, not completion
    options = RouteOptions(iterations=2, budget=300_000)
    return route_board(read.static, read.placement, read.routing, {}, {}, facts, rules, options)


@pytest.mark.parametrize("board", BOARDS, ids=lambda b: b.stem)
def test_same_result_with_and_without_the_kernel(board: Path) -> None:
    fast, slow = both(lambda: route(board))
    assert fast == slow
