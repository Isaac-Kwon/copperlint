"""Shapes of the approved design intent for the board view."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Outline,
    Placement,
    Polygon,
    RuleArea,
    StackUp,
)
from copperlint.io.kicad_file.reader import load_board
from copperlint.render.intent_shapes import intent_shapes, to_wire
from copperlint.rules.builtin._extent import cover

MM = 1_000_000
ROOT = Path(__file__).resolve().parents[3]
HASP = ROOT / "fixtures" / "boards" / "hasp-switchplate" / "HASwitchPlate.kicad_pcb"


def _rect(x0: int, y0: int, x1: int, y1: int) -> Polygon:
    pts = [[x0 * MM, y0 * MM], [x1 * MM, y0 * MM], [x1 * MM, y1 * MM], [x0 * MM, y1 * MM]]
    return Polygon(np.array(pts, dtype=np.int64))


def _board() -> tuple[BoardStatic, Placement]:
    court = (_rect(-1, -1, 1, 1),)
    fps = tuple(Footprint(r, u, "X:Y", (), courtyard_mount=court) for r, u in (("U1", "u1"), ("C1", "u2")))
    static = BoardStatic(
        fps,
        (),
        StackUp((), 1_600_000),
        rule_areas=(RuleArea("antenna", ("F.Cu",), _rect(20, 0, 24, 4), ("tracks",)),),
        origin=(100 * MM, 50 * MM),
    )
    placement = Placement(
        x=np.array([5 * MM, 15 * MM], dtype=np.int64),
        y=np.array([5 * MM, 5 * MM], dtype=np.int64),
        rot=np.array([0, 0], dtype=np.int64),
        side=np.array([0, 0], dtype=np.int8),
        locked=np.array([False, False]),
        outline=Outline(_rect(0, 0, 30, 20)),
    )
    return static, placement


def _ok(**fields: Any) -> dict[str, Any]:
    return {"status": "approved", **fields}


SQUARE = [[101, 51], [103, 51], [103, 53]]
INTENT: dict[str, Any] = {
    "groups": [
        _ok(id="CORE", components=["U1", "C1", "Q9"]),
        {"id": "LATER", "status": "proposed", "components": ["U1"]},
    ],
    "anchors": [_ok(id="J", component="U1", edge="W", at_mm=[100, 55])],
    "partitions": [_ok(id="A", components=["U1"], region_mm=SQUARE)],
    "constraints": [
        _ok(id="R", kind="CON-REGION", polygon_mm=SQUARE),
        _ok(id="P", kind="CON-REGION", frame="part", relative_to="C1", polygon_mm=[[0, 0], [1, 0], [1, 1]]),
    ],
    "keepouts": [_ok(id="ANT", rule_area="antenna"), _ok(id="BODY", courtyard_of="C1")],
}


def test_every_kind_in_a_fixed_order_and_only_approved_entries() -> None:
    static, placement = _board()
    shapes = intent_shapes(static, placement, INTENT)
    assert [(s.kind, s.entry, s.closed) for s in shapes] == [
        ("anchor", "anchors/J", False),
        ("anchor", "anchors/J", True),
        ("group", "groups/CORE", True),
        ("keepout", "keepouts/ANT", True),
        ("keepout", "keepouts/BODY", True),
        ("partition", "partitions/A", True),
        ("region", "constraints/P", True),
        ("region", "constraints/R", True),
    ]
    reordered = {k: list(reversed(v)) for k, v in INTENT.items()}
    assert intent_shapes(static, placement, reordered) == shapes


def test_an_inset_anchor_line_is_drawn_inside_the_edge() -> None:
    static, placement = _board()
    intent = {"anchors": [_ok(id="J", component="U1", edge="W", inset_mm=0.5)]}
    wire = to_wire(static, intent_shapes(static, placement, intent))
    assert [w["points_mm"] for w in wire if not w["closed"]] == [[[100.5, 54.0], [100.5, 56.0]]]


def test_frames_and_wire_form() -> None:
    static, placement = _board()
    wire = {
        (w["entry"], w["closed"]): w["points_mm"]
        for w in to_wire(static, intent_shapes(static, placement, INTENT))
    }
    assert wire["anchors/J", False] == [[100.0, 54.0], [100.0, 56.0]]  # west edge, over the part's courtyard
    assert [100.0, 54.4] in wire["anchors/J", True]
    assert wire["partitions/A", True] == SQUARE
    assert wire["constraints/P", True][0] == [115.0, 55.0]


def test_group_hull_on_a_committed_board_contains_its_members() -> None:
    read = load_board(HASP)
    static, placement = read.static, read.placement
    intent = {"groups": [_ok(id="CORE", components=["U1", "U2"])]}
    (hull,) = intent_shapes(static, placement, intent)
    xs, ys = [p[0] for p in hull.points], [p[1] for p in hull.points]
    for i, fp in enumerate(static.footprints):
        if fp.ref not in ("U1", "U2"):
            continue
        pose = int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i])
        for poly in cover(fp, pose):
            assert min(xs) <= poly.pts[:, 0].min() and poly.pts[:, 0].max() <= max(xs)
            assert min(ys) <= poly.pts[:, 1].min() and poly.pts[:, 1].max() <= max(ys)
