"""A tiny unrouted board as file text: three parts, a signal net, a supply net and GND."""

from __future__ import annotations


def _pad(number: str, x: float, net: str) -> str:
    return f'\t\t(pad "{number}" smd rect (at {x} 0) (size 1 1.2) (layers "F.Cu") (net "{net}"))\n'


def _part(k: int, ref: str, at: tuple[float, float], nets: tuple[str, str]) -> str:
    return (
        '\t(footprint "test:R"\n'
        '\t\t(layer "F.Cu")\n'
        f'\t\t(uuid "00000000-0000-0000-0000-00000000000{k}")\n'
        f"\t\t(at {at[0]} {at[1]})\n"
        f'\t\t(property "Reference" "{ref}" (at 0 0) (layer "F.SilkS"))\n'
        + _pad("1", -0.9, nets[0])
        + _pad("2", 0.9, nets[1])
        + "\t)\n"
    )


def board_text() -> str:
    return (
        '(kicad_pcb\n\t(version 20260206)\n\t(generator "test")\n'
        '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
        + _part(1, "R1", (5, 5), ("VCC", "SIG"))
        + _part(2, "R2", (12, 5), ("SIG", "GND"))
        + _part(3, "R3", (8.5, 10), ("VCC", "GND"))
        + '\t(gr_rect (start 0 0) (end 18 15) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n'
        ")\n"
    )
