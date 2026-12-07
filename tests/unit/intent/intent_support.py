"""Synthetic board and intent documents for the intent linter, approval and merge tests."""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any

import numpy as np

from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Net,
    Outline,
    Pad,
    PadKind,
    PadShape,
    Placement,
    Polygon,
    RuleArea,
    StackUp,
)
from copperlint.rules.base import Param

MM = 1_000_000
ORIGIN = (10 * MM, 20 * MM)
SYM = {n: f"/00000000-0000-0000-0000-00000000000{n}" for n in range(1, 10)}


def pad(number: str, net: str | None, function: str | None = None) -> Pad:
    return Pad(
        number=number,
        kind=PadKind.SMD,
        shape=PadShape.RECT,
        at=(0, 0),
        angle=0,
        size=(500_000, 500_000),
        layers=("F.Cu",),
        net=net,
        pinfunction=function,
    )


def fp(ref: str, n: int | None, pads: list[Pad], uuid: str | None = None) -> Footprint:
    return Footprint(
        ref=ref,
        fp_uuid=uuid or f"uuid-{ref}-{n}",
        lib_id="L:X",
        pads=tuple(pads),
        symbol_path=SYM[n] if n is not None else None,
    )


def rect(x0: int, y0: int, x1: int, y1: int) -> Polygon:
    return Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.int64))


def board(usb_n_class: str = "USB") -> tuple[BoardStatic, Placement]:
    fps = [
        fp("U1", 1, [pad("1", "VCC"), pad("2", "GND"), pad("3", "USB_P", "DP"), pad("4", "USB_N", "DM")]),
        fp("C1", 2, [pad("1", "VCC"), pad("2", "GND")]),
        fp("R1", 3, [pad("1", "USB_P"), pad("2", "SIG")]),
        fp("J1", 4, [pad("1", "VCC"), pad("2", "GND")]),
        fp("C2", 5, [pad("1", "VCC"), pad("2", "GND")]),
        fp("X1", None, [pad("1", None)], uuid="uuid-x1-a"),
        fp("X1", None, [pad("1", None)], uuid="uuid-x1-b"),
    ]
    fps.sort(key=lambda f: f.key)
    names = sorted({p.net for f in fps for p in f.pads if p.net})
    classes = {"USB_P": "USB", "USB_N": usb_n_class}
    nets = tuple(Net(n, net_class=classes.get(n, "Default")) for n in names)
    keepout = RuleArea("KO", ("F.Cu",), rect(30 * MM, 10 * MM, 40 * MM, 20 * MM), ("footprints",))
    static = BoardStatic(tuple(fps), nets, StackUp((), 1_600_000), rule_areas=(keepout,), origin=ORIGIN)
    n = len(fps)
    placement = Placement(
        x=np.arange(n, dtype=np.int64) * 3 * MM + 5 * MM,
        y=np.full(n, 5 * MM, dtype=np.int64),
        rot=np.zeros(n, dtype=np.int64),
        side=np.zeros(n, dtype=np.int8),
        locked=np.zeros(n, dtype=np.bool_),
        outline=Outline(rect(0, 0, 50 * MM, 40 * MM)),
    )
    return static, placement


def moved(placement: Placement, row: int, dx: int) -> Placement:
    return placement.with_pose(row, x=int(placement.x[row]) + dx)


def row_of(static: BoardStatic, ref: str) -> int:
    return next(i for i, f in enumerate(static.footprints) if f.ref == ref)


def prov(by: str = "ai", evidence: str | None = "because") -> dict[str, Any]:
    p: dict[str, Any] = {"by": by}
    if evidence is not None:
        p["evidence"] = evidence
    return p


def entry(id_: str, status: str = "proposed", by: str = "ai", **fields: Any) -> dict[str, Any]:
    return {"id": id_, "provenance": prov(by), "status": status, **fields}


def doc() -> dict[str, Any]:
    """A clean intent for ``board()``: no findings except the missing-priorities note."""
    return {
        "schema": "copperlint/intent@0",
        "project": {"name": "synthetic"},
        "components": {
            "U_MCU": {"sym_path": SYM[1], "ref": "U1"},
            "C_DEC": {"sym_path": SYM[2], "ref": "C1"},
            "R_ONE": {"sym_path": SYM[3], "ref": "R1"},
            "J_IN": {"sym_path": SYM[4], "ref": "J1"},
        },
        "groups": [entry("G1", components=["U_MCU", "C_DEC"], lead="U_MCU")],
        "anchors": [entry("A_J1", "approved", "human", component="J_IN", edge="W", external=True)],
        "partitions": [entry("P_DIG", components=["U_MCU"], ground_policy="solid_partitioned")],
        "net_classes": [
            entry("NC_USB", nets=["USB_P", "USB_N"], kind="high_speed"),
            entry("NC_PWR", nets=["VCC", "GND"], kind="power"),
        ],
        "diff_pairs": [entry("DP_USB", p="USB_P", n="USB_N")],
        "current_paths": [entry("CP1", **{"from": "J_IN.1", "to": "C_DEC.1"}, current_a=0.5)],
        "proximity_rules": [
            entry("DECAP1", rule="PROX-DECAP", component="C_DEC", target={"ref": "U_MCU", "pin": "1"}),
        ],
        "rules": {
            "PROX-DECAP": {
                "provenance": prov("human"),
                "status": "approved",
                "params": {"max_distance_mm": 3.0},
            }
        },
    }


def clone(d: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(d)


def fake_rules() -> list[Any]:
    return [
        SimpleNamespace(
            id="PROX-DECAP",
            params={
                "max_distance_mm": Param(2.0, "mm", "test", minimum=0.0),
                "mode": Param("hard", "none", "test", choices=("hard", "soft")),
            },
        )
    ]
