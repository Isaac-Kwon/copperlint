"""Synthetic boards for the facts tests: a tiny DSL over ``Footprint`` and ``Pad``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Footprint, Net, Pad, PadKind, PadShape, StackUp


@dataclass(frozen=True)
class Info:
    package_class: str = "unknown"
    height_nm: int | None = None


def pad(
    number: str,
    net: str | None = None,
    pintype: str | None = None,
    pinfunction: str | None = None,
    kind: PadKind = PadKind.SMD,
) -> Pad:
    return Pad(
        number=number,
        kind=kind,
        shape=PadShape.RECT,
        at=(0, 0),
        angle=0,
        size=(500_000, 500_000),
        layers=("F.Cu",),
        net=net,
        pinfunction=pinfunction,
        pintype=pintype,
    )


def fp(
    ref: str,
    lib_id: str,
    pads: list[Pad],
    value: str | None = None,
    attributes: tuple[str, ...] = (),
    fields: dict[str, str] | None = None,
) -> Footprint:
    f = dict(fields or {})
    if value is not None:
        f["Value"] = value
    return Footprint(
        ref=ref,
        fp_uuid=f"0000-{ref}".replace("#", "h"),
        lib_id=lib_id,
        pads=tuple(pads),
        fields=tuple(sorted(f.items())),
        attributes=tuple(sorted(attributes)),
    )


def board(*fps: Footprint, extra_nets: tuple[str, ...] = ()) -> BoardStatic:
    names = sorted({p.net for f in fps for p in f.pads if p.net} | set(extra_nets))
    return BoardStatic(
        tuple(sorted(fps, key=lambda f: f.key)), tuple(Net(n) for n in names), StackUp((), 1_600_000)
    )


def cap(ref: str, value: str, a: str, b: str, lib: str = "Capacitor_SMD:C_0402_1005Metric") -> Footprint:
    return fp(ref, lib, [pad("1", a), pad("2", b)], value)


def res(ref: str, value: str, a: str, b: str) -> Footprint:
    return fp(ref, "Resistor_SMD:R_0402_1005Metric", [pad("1", a), pad("2", b)], value)


def mcu(ref: str = "U1", vdd: str = "+3V3", extra: list[Pad] | None = None, typed: bool = True) -> Footprint:
    return fp(
        ref,
        "Package_QFP:LQFP-32",
        [
            pad("1", vdd, "power_in" if typed else None, "VDD"),
            pad("2", "GND", "power_in" if typed else None, "VSS"),
            pad("3", None, "bidirectional", "PA0"),
            *(extra or []),
        ],
        "STM32",
    )


def by_id(items: list[dict[str, Any]], key: str, value: str) -> dict[str, Any]:
    return next(i for i in items if i[key] == value)
