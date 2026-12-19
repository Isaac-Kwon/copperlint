"""A code-built 4-layer board for router tests: 0402 decaps, SOIC-8, QFN-32 and two through-hole parts,
on F.Cu / In1.Cu / In2.Cu / B.Cu with GND and +3V3 as the plane nets."""

from __future__ import annotations

import math

from routed_board_builder import BoardSpec, PadSpec, PartSpec

from copperlint.core.model import BoardStatic, PadKind, Placement, Routing

COPPER = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


def _qfn32(at: tuple[float, float]) -> PartSpec:
    pads: list[PadSpec] = []
    pitch, half = 0.5, 2.4
    for side in range(4):
        for k in range(8):
            off = (k - 3.5) * pitch
            x, y = (
                (off, -half)
                if side == 0
                else (half, off)
                if side == 1
                else (off, half)
                if side == 2
                else (-half, off)
            )
            net = "GND" if k == 0 else "+3V3" if k == 1 else None
            pads.append(
                PadSpec(
                    str(side * 8 + k + 1), (x, y), net, size=(0.25, 0.8) if side % 2 == 0 else (0.8, 0.25)
                )
            )
    pads.append(PadSpec("33", (0.0, 0.0), "GND", size=(3.2, 3.2)))
    return PartSpec("U2", pads, at)


def four_layer_board() -> tuple[BoardStatic, Placement, Routing]:
    soic = PartSpec(
        "U1",
        [
            PadSpec(
                str(i + 1),
                (-1.905 + 1.27 * (i % 4) if i < 4 else 1.905 - 1.27 * (i - 4), -2.7 if i < 4 else 2.7),
                "GND" if i == 3 else "+3V3" if i == 7 else None,
                size=(0.6, 1.5),
            )
            for i in range(8)
        ],
        (20.0, 10.0),
    )
    decaps = [
        PartSpec(
            f"C{i + 1}",
            [
                PadSpec("1", (-0.5, 0), "+3V3", size=(0.6, 0.6)),
                PadSpec("2", (0.5, 0), "GND", size=(0.6, 0.6)),
            ],
            (8.0 + 3.0 * i, 20.0 + math.floor(i / 3)),
        )
        for i in range(4)
    ]
    tht = [
        PartSpec(
            f"J{i + 1}",
            [
                PadSpec("1", (0, 0), "GND", kind=PadKind.THT, size=(1.7, 1.7), drill=1.0),
                PadSpec("2", (2.54, 0), "+3V3", kind=PadKind.THT, size=(1.7, 1.7), drill=1.0),
            ],
            (5.0 + 12.0 * i, 35.0),
        )
        for i in range(2)
    ]
    spec = BoardSpec(
        parts=[soic, _qfn32((20.0, 25.0)), *decaps, *tht],
        copper=COPPER,
        core_mm=0.2,
        plane_nets=("GND", "+3V3"),
    )
    return spec.build()
