"""Synthetic boards for the assembly tests: parts with symbol paths, facts and approved intent entries."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic, Footprint, Net, Pad, PadKind, PadShape, StackUp
from copperlint.intent.facts import extract_facts

Spec = tuple[str, str | None, str | None, str | None]
"""(pad number, net, pintype, pinfunction)"""


def _pad(s: Spec) -> Pad:
    number, net, pintype, pinfunction = s
    return Pad(
        number=number,
        kind=PadKind.SMD,
        shape=PadShape.RECT,
        at=(0, 0),
        angle=0,
        size=(500_000, 500_000),
        layers=("F.Cu",),
        net=net,
        pinfunction=pinfunction,
        pintype=pintype,
    )


def sym(sheet: str, ref: str) -> str:
    """Symbol path of ``ref`` on a sheet; the sheet is ``"A"`` or ``"A/B"``; the last segment is the part."""
    return "/" + "/".join(["s" + p for p in sheet.split("/")] + ["p" + ref.replace("_", "-")])


def part(
    ref: str,
    lib: str,
    pads: list[Spec],
    *,
    sheet: str = "A",
    value: str | None = None,
    fields: Mapping[str, str] | None = None,
) -> Footprint:
    f = dict(fields or {})
    if value is not None:
        f["Value"] = value
    return Footprint(
        ref=ref,
        fp_uuid=f"u-{ref}",
        lib_id=lib,
        pads=tuple(_pad(s) for s in pads),
        symbol_path=sym(sheet, ref),
        fields=tuple(sorted(f.items())),
    )


def cap(ref: str, a: str, b: str = "GND", *, sheet: str = "A", value: str = "100n") -> Footprint:
    return part(
        ref,
        "Capacitor_SMD:C_0402_1005Metric",
        [("1", a, None, None), ("2", b, None, None)],
        sheet=sheet,
        value=value,
    )


def res(ref: str, a: str, b: str, *, sheet: str = "A", value: str = "10k") -> Footprint:
    return part(
        ref,
        "Resistor_SMD:R_0402_1005Metric",
        [("1", a, None, None), ("2", b, None, None)],
        sheet=sheet,
        value=value,
    )


def ind(ref: str, a: str, b: str, *, sheet: str = "A") -> Footprint:
    return part(
        ref,
        "Inductor_SMD:L_0603_1608Metric",
        [("1", a, None, None), ("2", b, None, None)],
        sheet=sheet,
        value="2u2",
    )


def ic(ref: str, rails: list[str], signals: list[str] | None = None, *, sheet: str = "A") -> Footprint:
    pads: list[Spec] = [(str(i + 1), r, "power_in", "VDD") for i, r in enumerate(rails)]
    pads.append((str(len(pads) + 1), "GND", "power_in", "VSS"))
    for s in signals or []:
        pads.append((str(len(pads) + 1), s, "bidirectional", s))
    return part(ref, "Package_QFP:LQFP-32", pads, sheet=sheet, value=ref)


def xtal(ref: str, a: str, b: str, *, sheet: str = "A") -> Footprint:
    return part(
        ref,
        "Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm",
        [("1", a, None, None), ("2", "GND", None, None), ("3", b, None, None), ("4", "GND", None, None)],
        sheet=sheet,
        value="8MHz",
    )


def conn(ref: str, nets: list[str], *, sheet: str = "A") -> Footprint:
    return part(
        ref,
        "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        [(str(i + 1), n, None, None) for i, n in enumerate(nets)],
        sheet=sheet,
    )


def hole(ref: str) -> Footprint:
    return part(ref, "MountingHole:MountingHole_3.2mm_M3", [("1", None, None, None)], sheet="A")


def build(
    parts: list[Footprint], intent: Mapping[str, Any] | None = None
) -> tuple[BoardStatic, dict[str, Any], dict[str, Any]]:
    names = sorted({p.net for f in parts for p in f.pads if p.net})
    static = BoardStatic(
        tuple(sorted(parts, key=lambda f: f.key)), tuple(Net(n) for n in names), StackUp((), 1_600_000)
    )
    doc: dict[str, Any] = dict(intent or {})
    return static, extract_facts(static, None, doc, {}), doc


def entry(id_: str, **fields: Any) -> dict[str, Any]:
    return {"id": id_, "status": "approved", **fields}


def clusters_by_seed(doc: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Cluster of each seed ref."""
    return {c["seed"]["ref"]: c for c in doc["clusters"] if c.get("seed")}


def refs(cluster: Mapping[str, Any]) -> list[str]:
    return sorted(m["ref"] for m in cluster["members"])
