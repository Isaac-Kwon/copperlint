"""Seeded synthetic boards for the placer tests and benchmarks (importable by name, see conftest)."""

from __future__ import annotations

import random
from collections.abc import Mapping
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
    Routing,
    StackUp,
)
from copperlint.intent.facts import extract_facts

MM = 1_000_000


def rect(x0: int, y0: int, x1: int, y1: int) -> Polygon:
    return Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.int64))


def _pad(number: str, x: int, y: int, w: int, h: int, net: str | None) -> Pad:
    return Pad(number, PadKind.SMD, PadShape.RECT, (x, y), 0, (w, h), ("F.Cu",), net=net)


def synth(
    n: int,
    seed: int,
    *,
    off_board: bool = False,
    utilisation: float = 0.35,
) -> tuple[BoardStatic, Placement, Routing, Mapping[str, Any]]:
    """``n`` footprints: ICs with decoupling caps, resistors, signal nets of 2 to 4 pins, GND / +3V3 planes.

    The start placement is random inside the outline (or stacked right of it with ``off_board``).
    """
    rng = random.Random(seed)
    kinds: list[str] = []
    n_ic = max(1, n // 8)
    for i in range(n):
        kinds.append("ic" if i < n_ic else "cap" if i < n_ic + n // 3 else "res")
    nets = ["GND", "+3V3"] + [f"S{k}" for k in range(max(4, n // 2))]
    fps: list[tuple[Footprint, int, int]] = []
    pool = list(range(2, len(nets)))
    for i, kind in enumerate(kinds):
        ref = {"ic": "U", "cap": "C", "res": "R"}[kind] + str(i + 1)
        if kind == "ic":
            w, h = 4 * MM, 4 * MM
            pads = [
                _pad(
                    str(p + 1),
                    (-1_500_000 if p < 4 else 1_500_000),
                    (p % 4) * 1_000_000 - 1_500_000,
                    500_000,
                    300_000,
                    "+3V3" if p == 0 else "GND" if p == 1 else nets[rng.choice(pool)],
                )
                for p in range(8)
            ]
            lib, fields = "Package_DFN_QFN:QFN-24-1EP_4x4mm_P0.5mm", (("Value", "MCU"),)
        elif kind == "cap":
            w, h = 1_600_000, 900_000
            pads = [
                _pad(
                    "1",
                    -500_000,
                    0,
                    500_000,
                    600_000,
                    "+3V3" if rng.random() < 0.6 else nets[rng.choice(pool)],
                ),
                _pad("2", 500_000, 0, 500_000, 600_000, "GND"),
            ]
            lib, fields = "Capacitor_SMD:C_0402_1005Metric", (("Value", "100n"),)
        else:
            w, h = 1_600_000, 900_000
            pads = [
                _pad("1", -500_000, 0, 500_000, 600_000, nets[rng.choice(pool)]),
                _pad("2", 500_000, 0, 500_000, 600_000, nets[rng.choice(pool)]),
            ]
            lib, fields = "Resistor_SMD:R_0402_1005Metric", (("Value", "10k"),)
        fp = Footprint(
            ref=ref,
            fp_uuid=f"9b0f3e11-0000-4000-8000-{i:012d}",
            symbol_path=f"/5d1e7c2a-0000-4000-8000-{i:012d}",
            lib_id=lib,
            pads=tuple(pads),
            courtyard_mount=(rect(-w // 2, -h // 2, w // 2, h // 2),),
            fields=tuple(sorted(fields)),
            attributes=("smd",),
        )
        fps.append((fp, w, h))
    fps.sort(key=lambda t: t[0].key)
    area = sum(w * h for _, w, h in fps)
    ow = int((area / utilisation * 4 / 3) ** 0.5)
    ow = max(ow, 24 * MM)
    ow, oh = ow - ow % 100_000, (ow * 3 // 4) - (ow * 3 // 4) % 100_000
    used = sorted({p.net for fp, _, _ in fps for p in fp.pads if p.net is not None})
    static = BoardStatic(tuple(f for f, _, _ in fps), tuple(Net(k) for k in used), StackUp((), 1_600_000))
    xs: list[int] = []
    ys: list[int] = []
    for k, (_, w, h) in enumerate(fps):
        if off_board:
            xs.append(ow + 2 * MM + w // 2)
            ys.append(k * (h + MM))
        else:
            xs.append(rng.randrange(w, ow - w, 100_000))
            ys.append(rng.randrange(h, oh - h, 100_000))
    placement = Placement(
        x=np.array(xs, dtype=np.int64),
        y=np.array(ys, dtype=np.int64),
        rot=np.zeros(n, dtype=np.int64),
        side=np.zeros(n, dtype=np.int8),
        locked=np.zeros(n, dtype=np.bool_),
        outline=Outline(rect(0, 0, ow, oh)),
    )
    facts = extract_facts(static, Routing(), {}, {})
    return static, placement, Routing(), facts


def pot_board() -> tuple[BoardStatic, Placement, Routing, Mapping[str, Any]]:
    """40 x 20 mm board, three courtyard-less 3-pin through-hole "pots" (2.75 mm pads at -5 / 0 / +5 mm, all
    netted) and two 0603 parts with courtyards, every part stacked at one point."""
    fps: list[Footprint] = []
    for k in range(3):
        pads = tuple(
            Pad(
                str(p + 1),
                PadKind.THT,
                PadShape.CIRCLE,
                (dx, 0),
                0,
                (2_750_000, 2_750_000),
                ("*.Cu",),
                drill=(1_200_000, 1_200_000),
                net=("GND", f"S{k}", "+3V3")[p],
            )
            for p, dx in enumerate((-5 * MM, 0, 5 * MM))
        )
        fps.append(
            Footprint(
                ref=f"RV{k + 1}",
                fp_uuid=f"9b0f3e11-0000-4000-8000-{k:012d}",
                symbol_path=f"/5d1e7c2a-0000-4000-8000-{k:012d}",
                lib_id="Potentiometer_THT:Pot_3pin",
                pads=pads,
                attributes=("through_hole",),
            )
        )
    for k in range(2):
        w, h = 2_200_000, 1_100_000
        fps.append(
            Footprint(
                ref=f"R{k + 1}",
                fp_uuid=f"9b0f3e11-0000-4000-8000-{k + 10:012d}",
                symbol_path=f"/5d1e7c2a-0000-4000-8000-{k + 10:012d}",
                lib_id="Resistor_SMD:R_0603_1608Metric",
                pads=(
                    _pad("1", -800_000, 0, 800_000, 950_000, f"S{k}"),
                    _pad("2", 800_000, 0, 800_000, 950_000, "GND"),
                ),
                courtyard_mount=(rect(-w // 2, -h // 2, w // 2, h // 2),),
                attributes=("smd",),
            )
        )
    fps.sort(key=lambda f: f.key)
    static = BoardStatic(
        tuple(fps), tuple(Net(k) for k in ("+3V3", "GND", "S0", "S1", "S2")), StackUp((), 1_600_000)
    )
    n = len(fps)
    pl = Placement(
        x=np.full(n, 20 * MM, dtype=np.int64),
        y=np.full(n, 10 * MM, dtype=np.int64),
        rot=np.zeros(n, dtype=np.int64),
        side=np.zeros(n, dtype=np.int8),
        locked=np.zeros(n, dtype=np.bool_),
        outline=Outline(rect(0, 0, 40 * MM, 20 * MM)),
    )
    return static, pl, Routing(), extract_facts(static, Routing(), {}, {})
