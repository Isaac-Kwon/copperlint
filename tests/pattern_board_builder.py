"""A synthetic multi-channel board for the layout pattern tests, built by code (no board file is committed).

On a 100 x 80 mm outline: 8 channels in one column (IC, series R, filter C, decap C) at 7.5 mm pitch, a
connector rail on the west edge (J1..J8, not channel members), a controller U0 with a daisy chain through the
channel ICs and SCLK / CS buses, a bank of 8 resistors between U0 and the header J9, and two op-amp legs
mirrored about x = 50 mm.

``sheets=True`` gives 8 sheet instances (symbol paths ``/<sheet>/<leaf>``, leaf ids equal across instances,
references like R101..R801). ``sheets=False`` gives flat symbol paths and permuted references, so nothing but
the netlist says which parts belong together.

Parts are named logically ("CH3/C1", "J4", "RB2", "A/RIN"); ``tokens`` maps a name to the symbol path that
intent entries use. All poses are in KiCad board coordinates (mm, y down, degrees).
"""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

PlacementName = Literal["ideal", "reference", "scrambled"]

WIDTH_MM = 100.0
HEIGHT_MM = 80.0
CHANNELS = 8
PITCH_MM = 7.5
FIRST_CHANNEL_Y_MM = 10.0
MIRROR_AXIS_MM = 50.0
CHANNEL_ROLES = ("U", "R", "C1", "C2")
LEG_ROLES = ("U", "RIN", "RFB", "CFB")

_NAMESPACE = uuid.UUID("7a1c4b52-0d8e-4f21-9a35-6c2b1e9d4f10")

# references of the flat variant, per channel role: permuted so that no column is another plus a constant
_FLAT_REFS: dict[str, tuple[str, tuple[int, ...]]] = {
    "U": ("U", (5, 2, 7, 1, 8, 4, 6, 3)),
    "R": ("R", (3, 8, 1, 6, 4, 7, 2, 5)),
    "C1": ("C", (7, 4, 2, 8, 5, 1, 3, 6)),
    "C2": ("C", (12, 15, 9, 13, 16, 10, 14, 11)),
}


@dataclass(frozen=True, slots=True)
class PadSpec:
    number: str
    x: float
    y: float
    w: float
    h: float
    net: str
    function: str = ""
    kind: str = "passive"


@dataclass(frozen=True, slots=True)
class PartSpec:
    name: str
    ref: str
    value: str
    lib: str
    path: str
    sheetname: str
    half: tuple[float, float]
    """Half width and height of the courtyard (footprint frame)."""
    pads: tuple[PadSpec, ...]
    x: float
    y: float
    rot: float = 0.0


def _id(text: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, text))


def _passive(a: str, b: str) -> tuple[PadSpec, ...]:
    return (PadSpec("1", -0.8, 0.0, 0.8, 0.9, a), PadSpec("2", 0.8, 0.0, 0.8, 0.9, b))


def _soic8(pins: tuple[tuple[str, str, str], ...]) -> tuple[PadSpec, ...]:
    """``pins``: (function, net, pin type) of pads 1..8: 1..4 down the left side, 5..8 up the right."""
    ys = (-1.905, -0.635, 0.635, 1.905)
    spots = [(-2.7, y) for y in ys] + [(2.7, y) for y in reversed(ys)]
    return tuple(
        PadSpec(str(i + 1), x, y, 1.5, 0.6, net, fn, kind)
        for i, ((x, y), (fn, net, kind)) in enumerate(zip(spots, pins, strict=True))
    )


_PASSIVE_HALF = (1.5, 0.75)
_IC_HALF = (3.7, 2.7)
_R_LIB = "Resistor_SMD:R_0603_1608Metric"
_C_LIB = "Capacitor_SMD:C_0603_1608Metric"
_IC_LIB = "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"


def _channel(k: int, sheets: bool) -> list[PartSpec]:
    """Channel ``k`` (1-based), in its ideal pose."""
    y = FIRST_CHANNEL_Y_MM + PITCH_MM * (k - 1)
    chain_in = "MOSI" if k == 1 else f"CHAIN{k - 1}"
    chain_out = "MISO" if k == CHANNELS else f"CHAIN{k}"
    ic = _soic8(
        (
            ("AIN", f"AIN{k}", "input"),
            ("GND", "GND", "power_in"),
            ("VDD", "+3V3", "power_in"),
            ("DIN", chain_in, "input"),
            ("DOUT", chain_out, "output"),
            ("SCLK", "SCLK", "input"),
            ("CS", "CS", "input"),
            ("REF", "VREF", "input"),
        )
    )
    rows: tuple[tuple[str, str, str, tuple[float, float], tuple[PadSpec, ...], float, float, float], ...]
    rows = (
        ("U", "ADC_CH", _IC_LIB, _IC_HALF, ic, 23.0, 0.0, 0.0),
        ("R", "100R", _R_LIB, _PASSIVE_HALF, _passive(f"IN{k}", f"AIN{k}"), 10.0, 0.0, 0.0),
        ("C1", "1nF", _C_LIB, _PASSIVE_HALF, _passive(f"AIN{k}", "GND"), 14.0, -1.4, 0.0),
        ("C2", "100nF", _C_LIB, _PASSIVE_HALF, _passive("+3V3", "GND"), 17.6, 0.635, 180.0),
    )
    out: list[PartSpec] = []
    for role, value, lib, half, pads, x, dy, rot in rows:
        name = f"CH{k}/{role}"
        if sheets:
            ref = {"U": f"U{k}", "R": f"R{k}01", "C1": f"C{k}01", "C2": f"C{k}02"}[role]
            path = f"/{_id(f'sheet/CH{k}')}/{_id(f'leaf/{role}')}"
            sheetname = f"/CH{k}/"
        else:
            prefix, numbers = _FLAT_REFS[role]
            ref = f"{prefix}{numbers[k - 1]}"
            path = f"/{_id(f'flat/{name}')}"
            sheetname = "/"
        out.append(PartSpec(name, ref, value, lib, path, sheetname, half, pads, x, y + dy, rot))
    return out


def _single(
    name: str,
    ref: str,
    value: str,
    lib: str,
    half: tuple[float, float],
    pads: tuple[PadSpec, ...],
    at: tuple[float, float],
    rot: float = 0.0,
) -> PartSpec:
    return PartSpec(name, ref, value, lib, f"/{_id(f'root/{name}')}", "/", half, pads, at[0], at[1], rot)


def _rail() -> list[PartSpec]:
    return [
        _single(
            f"J{k}",
            f"J{k}",
            "AIN",
            "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
            (2.0, 2.6),
            (PadSpec("1", 0.0, -1.27, 1.7, 1.7, f"IN{k}"), PadSpec("2", 0.0, 1.27, 1.7, 1.7, "GND")),
            (3.0, FIRST_CHANNEL_Y_MM + PITCH_MM * (k - 1)),
        )
        for k in range(1, CHANNELS + 1)
    ]


def _controller() -> list[PartSpec]:
    left = (
        ("MOSI", "MOSI", "output"),
        ("MISO", "MISO", "input"),
        ("SCLK", "SCLK", "output"),
        ("CS", "CS", "output"),
        ("VDD", "+3V3", "power_in"),
        ("GND", "GND", "power_in"),
        ("VREF", "VREF", "output"),
        ("NC8", "", "no_connect"),
        ("NC9", "", "no_connect"),
        ("NC10", "", "no_connect"),
    )
    right = tuple((f"IO{k}", f"BK{k}", "output") for k in range(1, 9)) + (
        ("NC19", "", "no_connect"),
        ("NC20", "", "no_connect"),
    )
    pads = [PadSpec(str(i + 1), -3.2, -9.0 + 2.0 * i, 1.4, 0.8, n, f, t) for i, (f, n, t) in enumerate(left)]
    pads += [PadSpec(str(i + 11), 3.2, 9.0 - 2.0 * i, 1.4, 0.8, n, f, t) for i, (f, n, t) in enumerate(right)]
    u0 = _single("U0", "U0", "MCU", "Package_SO:SOIC-20W", (4.2, 10.0), tuple(pads), (42.0, 30.0))
    bank = [
        _single(f"RB{k}", f"RB{k}", "33R", _R_LIB, _PASSIVE_HALF, _passive(f"BK{k}", f"HDR{k}"), (52.0, y))
        for k, y in ((k, 39.0 - 2.0 * (k - 1)) for k in range(1, 9))
    ]
    header = _single(
        "J9",
        "J9",
        "IO",
        "Connector_PinHeader_2.00mm:PinHeader_1x08_P2.00mm_Vertical",
        (1.5, 8.5),
        tuple(PadSpec(str(k), 0.0, 7.0 - 2.0 * (k - 1), 1.35, 1.35, f"HDR{k}") for k in range(1, 9)),
        (60.0, 32.0),
    )
    return [u0, *bank, header]


def _legs() -> list[PartSpec]:
    out: list[PartSpec] = []
    for leg, n in (("A", 9), ("B", 10)):
        ic = _soic8(
            (
                ("OUT", f"OUT{leg}", "output"),
                ("IN-", f"SUM{leg}", "input"),
                ("IN+", "VREF", "input"),
                ("V-", "GND", "power_in"),
                ("NC5", "", "no_connect"),
                ("NC6", "", "no_connect"),
                ("V+", "+3V3", "power_in"),
                ("NC8", "", "no_connect"),
            )
        )
        rows = (
            ("U", f"U{n}", "OPAMP", _IC_LIB, _IC_HALF, ic, 40.0, 68.0),
            ("RIN", f"R{n}01", "1k", _R_LIB, _PASSIVE_HALF, _passive(f"DRV{leg}", f"SUM{leg}"), 33.0, 66.0),
            ("RFB", f"R{n}02", "10k", _R_LIB, _PASSIVE_HALF, _passive(f"SUM{leg}", f"OUT{leg}"), 33.0, 70.0),
            ("CFB", f"C{n}01", "22pF", _C_LIB, _PASSIVE_HALF, _passive(f"SUM{leg}", f"OUT{leg}"), 46.0, 68.0),
        )
        for role, ref, value, lib, half, pads, x, y in rows:
            part = _single(f"{leg}/{role}", ref, value, lib, half, pads, (x, y))
            if leg == "B":  # mirror image of leg A about the vertical axis
                part = replace(part, x=2 * MIRROR_AXIS_MM - x, rot=180.0)
            out.append(part)
    return out


def _is_reference_part(name: str) -> bool:
    """Placed in the ``reference`` placement: channel 1, U0, rail, bank with its header, mirror leg A."""
    return not (name.startswith("B/") or (name.startswith("CH") and not name.startswith("CH1/")))


def parts(*, sheets: bool = True, placement: PlacementName = "ideal", seed: int = 0) -> list[PartSpec]:
    """Every part with its pose. ``seed`` is used by ``scrambled`` only."""
    out = [p for k in range(1, CHANNELS + 1) for p in _channel(k, sheets)]
    out += _rail() + _controller() + _legs()
    if placement == "reference":
        parked = 0
        for i, p in enumerate(out):
            if not _is_reference_part(p.name):
                col, row = divmod(parked, 8)
                out[i] = replace(p, x=110.0 + 10.0 * col, y=5.0 + 9.0 * row)
                parked += 1
    elif placement == "scrambled":
        rng = random.Random(seed)
        out = [
            replace(
                p,
                x=rng.randrange(50, int(WIDTH_MM) * 10 - 50) / 10,
                y=rng.randrange(50, int(HEIGHT_MM) * 10 - 50) / 10,
                rot=float(90 * rng.randrange(4)),
            )
            for p in out
        ]
    elif placement != "ideal":
        raise ValueError(f"unknown placement {placement!r}")
    return out


def tokens(*, sheets: bool = True) -> dict[str, str]:
    """Logical part name -> symbol path."""
    return {p.name: p.path for p in parts(sheets=sheets)}


def _num(v: float) -> str:
    return f"{round(v, 6):g}"


def _footprint(p: PartSpec) -> str:
    fp_id = _id(f"fp/{p.name}")
    pads = ""
    for pad in p.pads:
        net = f' (net "{pad.net}")' if pad.net else ""
        function = f' (pinfunction "{pad.function}")' if pad.function else ""
        pads += (
            f' (pad "{pad.number}" smd rect (at {_num(pad.x)} {_num(pad.y)} {_num(p.rot)})'
            f' (size {_num(pad.w)} {_num(pad.h)}) (layers "F.Cu" "F.Paste" "F.Mask"){net}{function}'
            f' (pintype "{pad.kind}") (uuid "{_id(f"pad/{p.name}/{pad.number}")}"))\n'
        )
    hx, hy = p.half
    return (
        f'(footprint "{p.lib}" (layer "F.Cu") (uuid "{fp_id}")\n'
        f" (at {_num(p.x)} {_num(p.y)} {_num(p.rot)})\n"
        f' (property "Reference" "{p.ref}" (at 0 0 {_num(p.rot)}) (layer "F.SilkS") (hide yes))\n'
        f' (property "Value" "{p.value}" (at 0 0 {_num(p.rot)}) (layer "F.Fab") (hide yes))\n'
        f' (path "{p.path}") (sheetname "{p.sheetname}")\n'
        f" (attr smd)\n{pads}"
        f" (fp_rect (start {_num(-hx)} {_num(-hy)}) (end {_num(hx)} {_num(hy)})"
        f' (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd")'
        f' (uuid "{_id(f"crtyd/{p.name}")}"))\n'
        ")\n"
    )


def board_text(*, sheets: bool = True, placement: PlacementName = "ideal", seed: int = 0) -> str:
    """The board as ``.kicad_pcb`` text."""
    outline = (
        f"(gr_rect (start 0 0) (end {_num(WIDTH_MM)} {_num(HEIGHT_MM)}) (stroke (width 0.1) (type default))"
        f' (fill no) (layer "Edge.Cuts") (uuid "{_id("outline")}"))\n'
    )
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness 1.6)) (paper "A4")\n'
        '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user)'
        ' (31 "F.CrtYd" user "F.Courtyard") (35 "F.Fab" user))\n(setup)\n'
        + outline
        + "".join(_footprint(p) for p in parts(sheets=sheets, placement=placement, seed=seed))
        + ")\n"
    )


def write_board(
    path: Path, *, sheets: bool = True, placement: PlacementName = "ideal", seed: int = 0
) -> Path:
    path.write_text(board_text(sheets=sheets, placement=placement, seed=seed), encoding="utf-8", newline="\n")
    return path


def intent(*, approved: bool, sheets: bool = True) -> dict[str, Any]:
    """A ``copperlint/intent@0`` document with the ``layout_patterns`` entries of this board."""
    t = tokens(sheets=sheets)
    ks = range(1, CHANNELS + 1)

    def entry(entry_id: str, kind: str, **fields: Any) -> dict[str, Any]:
        provenance = (
            {"by": "human", "evidence": "test board"}
            if approved
            else {"by": "auto", "source": "patterns-detect@1", "evidence": "test board"}
        )
        status = "approved" if approved else "proposed"
        return {"id": entry_id, "kind": kind, "status": status, "provenance": provenance, **fields}

    entries = [
        entry(
            "adc",
            "array",
            roles=["adc", "r_in", "c_filt", "c_dec"],
            lead=0,
            reference=0,
            channels=[{"id": f"CH{k}", "parts": [t[f"CH{k}/{r}"] for r in CHANNEL_ROLES]} for k in ks],
            lattice={"pitch_mm": [0, PITCH_MM], "per_row": CHANNELS, "order": "row_major"},
            order_from={"chain": "adc_chain"},
        ),
        entry(
            "adc_chain",
            "chain",
            links=[{"from": f"{t[f'CH{k}/U']}.DOUT", "to": f"{t[f'CH{k + 1}/U']}.DIN"} for k in ks[:-1]],
            array="adc",
        ),
        entry(
            "jacks",
            "edge_rail",
            parts=[t[f"J{k}"] for k in ks],
            edge="W",
            pitch_mm=PITCH_MM,
            array="adc",
        ),
        entry(
            "ctl_bank",
            "bank",
            source=t["U0"],
            source_pins=[f"{t['U0']}.{10 + k}" for k in ks],
            parts=[t[f"RB{k}"] for k in ks],
        ),
        entry(
            "ain1_flow",
            "flow",
            stages=[[t["J1"]], [t["CH1/R"]], [t["CH1/C1"]], [t["CH1/U"]]],
            direction="E",
        ),
        entry(
            "outs",
            "mirror",
            roles=["opamp", "r_in", "r_fb", "c_fb"],
            channels=[{"id": leg, "parts": [t[f"{leg}/{r}"] for r in LEG_ROLES]} for leg in ("A", "B")],
            relation="mirror_x",
            axis_mm=MIRROR_AXIS_MM,
        ),
    ]
    return {
        "schema": "copperlint/intent@0",
        "project": {"name": "pattern_board"},
        "layout_patterns": entries,
    }
