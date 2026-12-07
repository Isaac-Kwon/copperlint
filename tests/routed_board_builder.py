"""Tiny synthetic routed boards for the routing-stage rule tests. Coordinates in mm (strings or numbers).

Same shape as the copper tests' builder, plus pad pin types and a stack-up with copper thickness."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from copperlint.copper import CopperModel, PadRef
from copperlint.core.model import (
    Arc,
    BoardStatic,
    FilledPolygon,
    Footprint,
    Net,
    Outline,
    Pad,
    PadKind,
    PadShape,
    Placement,
    Polygon,
    Routing,
    StackLayer,
    StackUp,
    Track,
    Via,
    ViaKind,
    Zone,
)
from copperlint.core.units import mm_to_nm


def nm(v: float | str) -> int:
    return mm_to_nm(v)


def P(x: float | str, y: float | str) -> tuple[int, int]:
    return (nm(x), nm(y))


def rect(x0: float, y0: float, x1: float, y1: float) -> Polygon:
    return Polygon(np.array([P(x0, y0), P(x1, y0), P(x1, y1), P(x0, y1)], dtype=np.int64))


def poly(*pts: tuple[float, float]) -> Polygon:
    return Polygon(np.array([P(x, y) for x, y in pts], dtype=np.int64))


def stackup(names: tuple[str, ...], core_mm: float | None = None, copper_mm: float = 0.035) -> StackUp:
    """Stack-up with ``core_mm`` of dielectric between copper layers (None: no stack-up in the file)."""
    if core_mm is None:
        layers = tuple(StackLayer(n, "copper") for n in names)
        return StackUp(layers, nm(1.6), from_file=False)
    rows: list[StackLayer] = []
    for i, n in enumerate(names):
        rows.append(StackLayer(n, "copper", thickness=nm(copper_mm)))
        if i < len(names) - 1:
            rows.append(StackLayer(f"d{i}", "core", thickness=nm(core_mm)))
    total = len(names) * nm(copper_mm) + (len(names) - 1) * nm(core_mm)
    return StackUp(tuple(rows), total, from_file=True)


@dataclass
class PadSpec:
    number: str
    at: tuple[float, float]
    net: str | None = None
    size: tuple[float, float] = (0.6, 0.6)
    kind: PadKind = PadKind.SMD
    shape: PadShape = PadShape.RECT
    layers: tuple[str, ...] | None = None
    zone_connect: str = "inherit"
    drill: float | None = None
    pintype: str | None = None


@dataclass
class PartSpec:
    ref: str
    pads: list[PadSpec]
    at: tuple[float, float] = (0.0, 0.0)
    rot_deg: int = 0
    bottom: bool = False


@dataclass
class BoardSpec:
    parts: list[PartSpec] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)
    arcs: list[Arc] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)
    zones: list[Zone] = field(default_factory=list)
    copper: tuple[str, ...] = ("F.Cu", "B.Cu")
    core_mm: float | None = None
    copper_mm: float = 0.035
    plane_nets: tuple[str, ...] = ()
    outline: Polygon | None = None

    def build(self) -> tuple[BoardStatic, Placement, Routing]:
        names = {p.net for part in self.parts for p in part.pads if p.net is not None}
        for t in (*self.tracks, *self.arcs, *self.vias):
            if t.net is not None:
                names.add(t.net)
        for z in self.zones:
            if z.net is not None:
                names.add(z.net)
        nets = tuple(Net(n, plane_net=n in self.plane_nets) for n in sorted(names))
        fps: list[tuple[Footprint, PartSpec]] = []
        for i, part in enumerate(self.parts):
            pads = []
            for ps in part.pads:
                layers = ps.layers
                if layers is None:
                    layers = ("*.Cu",) if ps.kind is PadKind.THT else ("F.Cu",)
                pads.append(
                    Pad(
                        number=ps.number,
                        kind=ps.kind,
                        shape=ps.shape,
                        at=P(*ps.at),
                        angle=0,
                        size=(nm(ps.size[0]), nm(ps.size[1])),
                        layers=tuple(sorted(layers)),
                        net=ps.net,
                        drill=(nm(ps.drill), nm(ps.drill)) if ps.drill else None,
                        zone_connect=ps.zone_connect,  # type: ignore[arg-type]
                        pintype=ps.pintype,
                    )
                )
            fps.append((Footprint(part.ref, f"u{i:05d}", "synth:part", tuple(pads)), part))
        fps.sort(key=lambda t: t[0].key)
        static = BoardStatic(
            footprints=tuple(f for f, _ in fps),
            nets=nets,
            stackup=stackup(self.copper, self.core_mm, self.copper_mm),
        )
        n = len(fps)
        outline = self.outline or rect(-5, -5, 200, 200)
        placement = Placement(
            x=np.array([nm(p.at[0]) for _, p in fps], dtype=np.int64),
            y=np.array([nm(p.at[1]) for _, p in fps], dtype=np.int64),
            rot=np.array([p.rot_deg * 1000 for _, p in fps], dtype=np.int64),
            side=np.array([1 if p.bottom else 0 for _, p in fps], dtype=np.int8),
            locked=np.zeros(n, dtype=np.bool_),
            outline=Outline(outline),
        )
        routing = Routing(tuple(self.tracks), tuple(self.arcs), tuple(self.vias), tuple(self.zones))
        return static, placement, routing

    def model(self) -> CopperModel:
        s, pl, r = self.build()
        return CopperModel(s, pl, r)


def two_pad(
    ref: str, at: tuple[float, float], net1: str | None, net2: str | None, dx: float = 1.0
) -> PartSpec:
    return PartSpec(
        ref,
        [PadSpec("1", (0.0, 0.0), net1), PadSpec("2", (dx, 0.0), net2)],
        at=at,
    )


def trk(
    x0: float, y0: float, x1: float, y1: float, w: float = 0.2, layer: str = "F.Cu", net: str | None = "N"
) -> Track:
    return Track(P(x0, y0), P(x1, y1), nm(w), layer, net)


def via(
    x: float,
    y: float,
    net: str | None = "N",
    size: float = 0.6,
    drill: float = 0.3,
    layers: tuple[str, str] = ("F.Cu", "B.Cu"),
    kind: ViaKind = ViaKind.THROUGH,
    **kw: object,
) -> Via:
    return Via(P(x, y), nm(size), nm(drill), layers, kind, net, **kw)  # type: ignore[arg-type]


def zone(layer: str, net: str | None, *rings: Polygon, **kw: object) -> Zone:
    outline = rings[0]
    return Zone(
        layers=(layer,),
        outline=outline,
        filled=tuple(FilledPolygon(layer, r) for r in rings),
        net=net,
        is_filled=True,
        **kw,  # type: ignore[arg-type]
    )


def pad_of(model: CopperModel, ref: str, number: str) -> PadRef:
    found = model.find_pads(ref, number)
    assert len(found) == 1, (ref, number, found)
    return found[0]
