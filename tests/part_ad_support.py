"""Boards and random moves shared by the PART-AD bound tests."""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Any

from soft_board_builder import MM, Part, build

from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.base import Move


def entry(
    pid: str,
    kind: str,
    comps: Sequence[str],
    *,
    boundary: Sequence[str] = (),
    region: Sequence[tuple[float, float]] | None = None,
) -> dict[str, Any]:
    e: dict[str, Any] = {
        "id": pid,
        "kind": kind,
        "components": list(comps),
        "ground_policy": "solid_partitioned",
        "provenance": {"source": "test"},
        "status": "approved",
    }
    if boundary:
        e["boundary_components"] = list(boundary)
    if region is not None:
        e["region_mm"] = [list(p) for p in region]
    return e


def square(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


ANALOG_SQUARE = square(0, 0, 10, 10)


def mixed_board() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    parts = [
        Part("A1", [("1", 0, 0, "N1"), ("2", MM, 0, "N2")], at=(0, 0), half=(MM, MM)),
        Part("A2", [("1", 0, 0, "N2"), ("2", MM, 0, "N5")], at=(4 * MM, 0), half=(MM, MM)),
        Part("A3", [("1", 0, 0, "N6")], at=(0, 4 * MM), half=(MM, MM)),
        Part("D1", [("1", 0, 0, "N3"), ("2", MM, 0, "N4")], at=(12 * MM, 0), half=(MM, MM)),
        Part("D2", [("1", 0, 0, "N3"), ("2", 0, MM, "N7")], at=(12 * MM, 5 * MM), half=(MM, MM)),
        Part("D3", [("1", 0, 0, "N4"), ("2", 0, MM, "N7"), ("3", 0, 0, "GND")], at=(16 * MM, 2 * MM)),
        Part("B1", [("1", 0, 0, "N5"), ("2", MM, 0, "N4")], at=(7 * MM, 0), half=(MM, MM)),
        Part("U1", [("1", 0, 0, "N3"), ("2", 0, 0, "N1"), ("3", 0, 0, "GND")], at=(6 * MM, 6 * MM)),
        Part("U2", [("1", 0, 0, "N8"), ("2", 0, 0, "N7")], at=(2 * MM, -5 * MM)),
    ]
    static, pl, _ = build(parts)
    intent = {
        "partitions": [
            entry("ANA", "analog", ["A1", "A2", "A3"], boundary=["B1"]),
            entry("DIG", "digital", ["D1", "D2", "D3"]),
        ]
    }
    return static, pl, intent


def ranked_board() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    """``mixed_board`` with a net of every speed rank from the intent: N7 a clock class (fast, 3), N4 bound to
    a spi interface (medium, 2), N3 with no speed information (slow, 1), the analog nets and GND quiet (0)."""
    static, pl, intent = mixed_board()
    approved = {"provenance": {"source": "test"}, "status": "approved"}
    intent = {
        **intent,
        "net_classes": [{"id": "CLK", "kind": "clock", "nets": ["N7"], **approved}],
        "interfaces": [{"id": "BUS", "profile": "builtin:spi@1", "bind": {"nets": ["N4"]}, **approved}],
    }
    return static, pl, intent


WEIGHT = 3.0


def _complement_board() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    parts = [
        Part("A1", [("1", 0, 0, "N1"), ("2", 0, 0, "SIG")], at=(5 * MM, 5 * MM)),
        Part("A2", [("1", 0, 0, "N2")], at=(7 * MM, 3 * MM)),
        Part("C1", [("1", 0, 0, "SIG")], at=(6 * MM, 6 * MM)),
        Part("LED", [("1", 0, 0, "L"), ("2", MM, 0, "N2")], at=(4 * MM, 4 * MM)),
        Part("X1", [("1", 0, 0, "L"), ("2", 0, 0, "N1")], at=(14 * MM, 4 * MM)),
    ]
    static, pl, _ = build(parts)
    return static, pl, {"partitions": [entry("ANA", "analog", ["A1", "A2"], region=ANALOG_SQUARE)]}


def _fixed_region_board() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    static, pl, intent = mixed_board()
    parts = intent["partitions"]
    parts[1] = entry("DIG", "digital", ["D1", "D2", "D3"], region=square(10, -4, 20, 10))
    return static, pl, intent


def _own_tolerance_board() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    static, pl, intent = mixed_board()
    lim = {
        "id": "L1", "rule": "PART-AD", "param": "boundary_tol_mm", "value": 0.3, "on": {"part": "B1"},
        "provenance": {"by": "human"}, "status": "approved",
    }  # fmt: skip
    return static, pl, {**intent, "limits": [lim]}


def _boundary_row_board() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    static, pl, intent = mixed_board()
    intent["partitions"][0] = entry("ANA", "analog", ["A1", "A2", "A3"], boundary=["B1", "U1"])
    return static, pl, intent


def isolator_board(boundary_of: Sequence[str]) -> tuple[BoardStatic, Placement, dict[str, Any]]:
    """A digital net from digital member D7 to the isolator ISO whose pad tree runs 10 mm through the drawn
    analog square; ISO is a boundary part of the partitions named in ``boundary_of``."""
    parts = [
        Part("A1", [("1", 0, 0, "A")], at=(5 * MM, 8 * MM)),
        Part("D7", [("1", 0, 0, "SPI"), ("2", 0, MM, "D")], at=(-5 * MM, 5 * MM), half=(MM // 4, MM // 4)),
        Part("ISO", [("1", 0, 0, "SPI"), ("2", MM, 0, "A")], at=(15 * MM, 5 * MM), half=(MM // 4, MM // 4)),
    ]
    static, pl, _ = build(parts)
    bound = {pid: ["ISO"] if pid in boundary_of else [] for pid in ("ANA", "DIG")}
    intent = {
        "partitions": [
            entry("ANA", "analog", ["A1"], boundary=bound["ANA"], region=ANALOG_SQUARE),
            entry("DIG", "digital", ["D7"], boundary=bound["DIG"], region=square(-10, 0, -2, 10)),
        ]
    }
    return static, pl, intent


def split_board() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    """The analog partition's ground split at its boundary: one hull around all its parts, which every move of
    an analog part reshapes."""
    static, pl, intent = mixed_board()
    intent["partitions"][0]["ground_policy"] = "split_at_boundary"
    return static, pl, intent


BOARDS = (
    mixed_board,
    _complement_board,
    _fixed_region_board,
    _own_tolerance_board,
    _boundary_row_board,
    split_board,
)


def random_move(rng: random.Random, pl: Placement, n: int) -> Move:
    kind = rng.choice(("translate", "translate", "rotate", "swap", "group"))
    rows = [rng.randrange(n)]
    if kind == "swap":
        rows.append(rng.randrange(n))
        if rows[1] == rows[0]:
            kind = "translate"
            rows.pop()
    elif kind == "group":
        rows += rng.sample(range(n), rng.randint(1, min(3, n - 1)))
        rows = list(dict.fromkeys(rows))
    xs: list[int] = []
    ys: list[int] = []
    rots: list[int] = []
    sides: list[int] = []
    dx, dy = rng.randint(-6, 6) * MM, rng.randint(-6, 6) * MM
    for k, r in enumerate(rows):
        x, y = int(pl.x[r]), int(pl.y[r])
        rot, side = int(pl.rot[r]), int(pl.side[r])
        if kind == "swap":
            o = rows[1 - k]
            x, y = int(pl.x[o]), int(pl.y[o])
        elif kind == "rotate":
            rot = rng.choice((0, 90_000, 180_000, 270_000, 45_000))
            side = rng.choice((side, 1 - side))
        else:
            x, y = x + dx, y + dy
            if rng.random() < 0.05:
                x, y = rng.randint(-8, 24) * MM, rng.randint(-8, 12) * MM
        xs.append(x)
        ys.append(y)
        rots.append(rot)
        sides.append(side)
    return Move(tuple(rows), tuple(xs), tuple(ys), tuple(rots), tuple(sides))
