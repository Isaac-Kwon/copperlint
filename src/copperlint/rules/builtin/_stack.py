"""The board stack-up as the impedance closed forms need it: per copper layer, the dielectric to the copper
layer above and below (thickness and permittivity). Pure; reads only ``StackUp``.

Dielectric layers between two copper layers (core, prepreg) are added in thickness and their permittivity
is the thickness-weighted mean. Solder mask is not a dielectric of the model. A gap with a missing
thickness or permittivity is unknown (``None``); nothing is assumed.
"""

from __future__ import annotations

from dataclasses import dataclass

from copperlint.core.model import StackUp
from copperlint.core.units import Nm

_DIELECTRIC = frozenset({"core", "prepreg"})


@dataclass(frozen=True, slots=True)
class Gap:
    height: Nm
    er_milli: int


@dataclass(frozen=True, slots=True)
class LayerGeom:
    name: str
    index: int
    thickness: Nm
    """Copper thickness; 0 when the file does not give it."""
    above: Gap | None
    """Dielectric to the next copper layer toward the top; None on the top layer or when unknown."""
    below: Gap | None


def layer_geometry(stackup: StackUp) -> list[LayerGeom] | None:
    """Geometry of every copper layer, top first; None when the file has no stack-up section."""
    if not stackup.from_file:
        return None
    cu: list[tuple[str, Nm]] = []
    gaps: list[Gap | None] = []
    acc_h = 0
    acc_e = 0
    ok = True
    started = False
    for layer in stackup.layers:
        if layer.kind == "copper":
            if started:
                gaps.append(Gap(acc_h, round(acc_e / acc_h)) if ok and acc_h > 0 else None)
            started = True
            acc_h = acc_e = 0
            ok = True
            cu.append((layer.name, layer.thickness or 0))
        elif layer.kind in _DIELECTRIC and started:
            if layer.thickness is None or layer.epsilon_r_milli is None:
                ok = False
            else:
                acc_h += layer.thickness
                acc_e += layer.thickness * layer.epsilon_r_milli
    out: list[LayerGeom] = []
    for i, (name, t) in enumerate(cu):
        above = gaps[i - 1] if i > 0 else None
        below = gaps[i] if i < len(gaps) else None
        out.append(LayerGeom(name, i, t, above, below))
    return out
