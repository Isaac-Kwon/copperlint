"""Intent entries and small boards for the constraint-rule tests (importable by name, see conftest)."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

from soft_board_builder import MM, Part, build, move_of, placed, run

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import Move, Rule, Violation

__all__ = [
    "MM",
    "Part",
    "build",
    "con",
    "intent_of",
    "move_of",
    "of_kind",
    "placed",
    "run",
    "run_con",
    "scene",
    "with_function",
]

PROV = {"by": "human", "source": "test"}


def con(kind: str, id_: str = "C1", status: str = "approved", **fields: Any) -> dict[str, Any]:
    """One ``constraints`` entry (approved unless told otherwise)."""
    return {
        "id": id_,
        "kind": kind,
        "purpose": "test",
        "provenance": PROV,
        "status": status,
        **fields,
    }


def intent_of(*entries: dict[str, Any], **sections: Any) -> dict[str, Any]:
    return {"constraints": list(entries), **sections}


def with_function(static: BoardStatic, ref: str, number: str, function: str) -> BoardStatic:
    """The board with pad ``number`` of ``ref`` given a pin function."""
    fps = []
    for fp in static.footprints:
        if fp.ref == ref:
            pads = tuple(
                dataclasses.replace(p, pinfunction=function) if p.number == number else p for p in fp.pads
            )
            fp = dataclasses.replace(fp, pads=pads)
        fps.append(fp)
    return dataclasses.replace(static, footprints=tuple(fps))


def run_con(
    rule: Rule,
    static: BoardStatic,
    placement: Placement,
    *entries: dict[str, Any],
    routing: Routing | None = None,
    **kw: Any,
) -> list[Violation]:
    return run(rule, static, placement, routing, intent=intent_of(*entries), **kw)[0]


def moves(placement: Placement, seq: Sequence[tuple[int, int, int, int, int]]) -> list[Move]:
    return [move_of(placement, r, x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]


# --------------------------------------------------------------------------- a scene with every kind


def scene() -> tuple[BoardStatic, Placement, dict[str, Any]]:
    """Six parts of different sizes and poses on one net, and one or two entries per placement-stage kind."""
    pads = [("1", 0, 0, "N")]
    parts = [
        Part("P0", [("1", 0, 0, "N"), ("2", MM, 0, "M")], at=(0, 0), half=(1_200_000, 700_000)),
        Part("P1", pads, at=(6 * MM, MM), rot=90_000, half=(MM, 500_000)),
        Part("P2", pads, at=(12 * MM, -2 * MM)),
        Part("P3", pads, at=(3 * MM, 8 * MM), side=1),
        Part("P4", pads, at=(15 * MM, 9 * MM), rot=45_000, half=(1_500_000, 600_000)),
        Part("P5", pads, at=(20 * MM, 0), half=(3 * MM, 2 * MM)),
    ]
    static, placement, _ = build(parts)
    entries = [
        con("CON-DIST", "D1", a="P0.1", b="P1.1", max_mm=4),
        con("CON-DIST", "D2", a="P2", b="P4", min_mm=6, measure="courtyard_gap"),
        con("CON-DIST", "D3", a="P3", b="P5", max_mm=12, measure="pad_gap"),
        con(
            "CON-REGION",
            "R1",
            components=["P0", "P1", "P2"],
            mode="keep_out",
            tol_mm=0.1,
            polygon_mm=[[2, -3], [9, -3], [9, 3], [2, 3]],
        ),  # fmt: skip
        con(
            "CON-REGION",
            "R2",
            components=["*"],
            mode="keep_out",
            frame="part",
            relative_to="P5",
            polygon_mm=[[-8, -4], [-4, -4], [-4, 4], [-8, 4]],
            basis="pads",
        ),  # fmt: skip
        con(
            "CON-REGION",
            "R3",
            components=["P2", "P4"],
            mode="keep_in",
            polygon_mm=[[8, -6], [20, -6], [20, 12], [8, 12]],
        ),  # fmt: skip
        con("CON-SIDE", "S1", components=["P0", "P1", "P3"], side="top"),
        con("CON-SIDE", "S2", components=["P4"], same_side_as="P3"),
        con("CON-ORIENT", "O1", components=["P0", "P1", "P4"], allowed_rot_deg=[0, 180], tol_deg=1),
        con("CON-ORIENT", "O2", components=["P2", "P4"], relative_to="P5", delta_deg=[0, 90]),
        con("CON-SPREAD", "X1", components=["P0", "P1", "P2", "P3"], max_extent_mm=12),
        con("CON-NET-LEN", "L1", net="N", max_length_mm=25, stage="placement"),
        con("CON-NET-LEN", "L2", **{"from": "P0.1", "to": "P2.1"}, max_length_mm=8),
    ]
    return static, placement, intent_of(*entries)


def of_kind(intent: dict[str, Any], kind: str) -> dict[str, Any]:
    return intent_of(*(e for e in intent["constraints"] if e["kind"] == kind))
