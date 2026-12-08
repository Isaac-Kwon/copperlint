"""The board stack-up as the impedance closed forms need it: per copper layer, the dielectric to the copper
layer above and below (thickness and permittivity). Pure; reads only ``StackUp``.

Dielectric layers between two copper layers (core, prepreg) are added in thickness and their permittivity
is the thickness-weighted mean. A gap with a missing thickness or permittivity is unknown (``None``);
nothing is assumed there. Solder mask is not part of a gap: ``LayerGeom.mask`` holds the coating of an outer
layer (thickness and permittivity from the stack-up when it lists the mask, else the caller's default).
"""

from __future__ import annotations

from dataclasses import dataclass

from copperlint.core.impedance import Coat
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
    mask: Coat | None = None
    """Solder mask over this layer (outer layers only; the top layer's mask is above, the bottom layer's
    below); None for inner layers or when no mask is assumed."""
    mask_source: str = ""
    """``stackup`` (thickness and permittivity listed), ``stackup+default`` (one of them filled in), or
    ``default``; empty without mask."""


def mask_of(stackup: StackUp, top: bool, default: Coat | None) -> tuple[Coat | None, str]:
    """The solder mask of the top (or bottom) side: from the stack-up layer when it lists one, with the
    ``default`` filling a missing thickness or permittivity, else the default alone (None: no mask)."""
    first = next((i for i, x in enumerate(stackup.layers) if x.kind == "copper"), None)
    last = max((i for i, x in enumerate(stackup.layers) if x.kind == "copper"), default=None)
    masks = [
        x
        for i, x in enumerate(stackup.layers)
        if x.kind == "soldermask"
        and first is not None
        and last is not None
        and (i < first if top else i > last)
    ]
    if not masks:
        return (default, "default") if default is not None else (None, "")
    m = masks[-1] if top else masks[0]  # the one nearest the copper
    th, er = m.thickness, m.epsilon_r_milli
    if th is not None and th <= 0:
        return None, ""
    if th is not None and er is not None:
        return Coat(th, er), "stackup"
    if default is None:
        return None, ""
    return Coat(th if th is not None else default.thickness, er if er is not None else default.er_milli), (
        "stackup+default"
    )


def layer_geometry(stackup: StackUp, default_mask: Coat | None = None) -> list[LayerGeom] | None:
    """Geometry of every copper layer, top first; None when the file has no stack-up section.
    ``default_mask`` is assumed over the outer layers when the stack-up does not list a mask."""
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
        mask, src = (None, "")
        if cu and i == 0:
            mask, src = mask_of(stackup, True, default_mask)
        elif cu and i == len(cu) - 1:
            mask, src = mask_of(stackup, False, default_mask)
        out.append(LayerGeom(name, i, t, above, below, mask, src))
    return out
