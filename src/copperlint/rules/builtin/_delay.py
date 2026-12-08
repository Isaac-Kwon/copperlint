"""Propagation delay of routed copper paths, from the board stack-up and the impedance core.

The delay of a piece of track depends on the layer it runs on: the effective permittivity of a microstrip
(outer layer) or of a stripline (inner layer) comes from ``copperlint.core.impedance`` with the width of the
track, the dielectric height and permittivity beside the layer and, on an outer layer, the solder mask. A via
or a through-hole barrel adds the delay of the dielectric it crosses (height times the square root of the
thickness-weighted permittivity of each gap; the copper of inner layers adds nothing). Pads and zone
traversals add none. All results are integer femtoseconds.

Layers without a qualifying reference plane beside them are still evaluated with the geometry of their
neighbouring dielectric (delay depends weakly on the reference) and are listed as ``unreferenced`` so the
caller can say so. A layer whose stack-up gap lacks thickness or permittivity cannot be evaluated: the path
is then not measured (``None``), nothing is assumed there.

Pure: reads the copper model and the stack-up, writes nothing. The module name starts with an underscore,
so the rule loader does not import it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Final

from copperlint.copper import CopperModel, CopperPath
from copperlint.core import impedance as imp
from copperlint.core.model import BoardStatic, Placement, Routing, StackUp
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import Param, RuleContext
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin._stack import LayerGeom, layer_geometry

MASK_PARAMS: Final[dict[str, Param]] = {
    "default_mask_um": Param(
        20.0,
        "um",
        "heuristic: solder mask thickness over an outer-layer trace when the stack-up does not list the mask "
        "(liquid photoimageable mask is commonly 12 to 25 um); 0 turns the mask correction off for "
        "such boards",
        minimum=0.0,
    ),
    "default_mask_dk": Param(
        3.5,
        "ratio",
        "heuristic: relative permittivity of the solder mask when the stack-up does not list it "
        "(commonly quoted 3.2 to 4.0)",
        minimum=1.0,
    ),
    "min_ref_coverage": Param(
        0.5,
        "ratio",
        "provisional default, as RET-VIA: a layer is a reference plane if its plane pours cover at least "
        "this share of the board outline area",
        minimum=0.0,
    ),
}
"""Parameters every delay-reading rule declares; copy them into the rule's own ``PARAMS``."""


@dataclass(frozen=True, slots=True)
class PathDelay:
    total_fs: int
    track_fs: int
    via_fs: int
    track_length: int
    """Copper length of the tracks and arcs on the path (nm)."""
    via_count: int
    unreferenced: tuple[str, ...] = field(default=())
    """Layers the path uses that have no qualifying reference plane beside them."""


class DelayModel:
    """Delay per layer and width, and of whole paths, for one board."""

    def __init__(
        self, ctx: RuleContext, cm: CopperModel, plane: frozenset[str], geoms: list[LayerGeom]
    ) -> None:
        self.cm = cm
        self.geoms = geoms
        self._cache: dict[tuple[str, int], tuple[int, bool] | None] = {}
        self.missing: set[str] = set()
        self._plane = plane
        self._min_cov = Fraction(str(float(ctx.param("min_ref_coverage", MASK_PARAMS))))

    @classmethod
    def build(
        cls, ctx: RuleContext, cm: CopperModel, plane: frozenset[str], stackup: StackUp
    ) -> DelayModel | None:
        """The model, or None when the board file has no stack-up section."""
        mask_um = float(ctx.param("default_mask_um", MASK_PARAMS))
        default_mask = (
            imp.Coat(
                mm_to_nm(mask_um / 1000.0), round(float(ctx.param("default_mask_dk", MASK_PARAMS)) * 1000)
            )
            if mask_um > 0
            else None
        )
        geoms = layer_geometry(stackup, default_mask)
        if geoms is None:
            return None
        return cls(ctx, cm, plane, geoms)

    # ------------------------------------------------------------------ layers

    def _geom(self, layer: str) -> LayerGeom | None:
        return next((g for g in self.geoms if g.name == layer), None)

    def fs_per_mm(self, layer: str, width: int) -> tuple[int, bool] | None:
        """``(delay fs per mm, referenced)`` of a trace of ``width`` on ``layer``; None when the stack-up
        does not say enough about the layer."""
        key = (layer, width)
        if key in self._cache:
            return self._cache[key]
        out = self._compute(layer, width)
        self._cache[key] = out
        if out is None:
            self.missing.add(layer)
        return out

    def _compute(self, layer: str, width: int) -> tuple[int, bool] | None:
        g = self._geom(layer)
        li = self.cm.layer_of(layer)
        if g is None or li is None or width <= 0:
            return None
        qual, _ = rc.reference_layers(self.cm, li, self._min_cov, self._plane)
        n = len(self.cm.layers)
        referenced = (li == 0 and 1 in qual) or (li == n - 1 and n - 2 in qual)
        referenced = referenced or (0 < li < n - 1 and li - 1 in qual and li + 1 in qual)
        if li == 0:
            if g.below is None:
                return None
            return imp.microstrip(
                width, g.below.height, g.thickness, g.below.er_milli, g.mask
            ).delay_fs_per_mm, referenced
        if li == n - 1:
            if g.above is None:
                return None
            return imp.microstrip(
                width, g.above.height, g.thickness, g.above.er_milli, g.mask
            ).delay_fs_per_mm, referenced
        if g.above is None or g.below is None:
            return None
        er = round(
            (g.above.er_milli * g.above.height + g.below.er_milli * g.below.height)
            / (g.above.height + g.below.height)
        )
        z = imp.offset_stripline(width, g.below.height, g.above.height, g.thickness, er)
        return z.delay_fs_per_mm, referenced

    def via_fs(self, a: int, b: int) -> int | None:
        """Delay of the barrel between copper layer indexes ``a`` and ``b``; None when a gap is unknown."""
        lo, hi = sorted((a, b))
        total = 0
        for i in range(lo, hi):
            gap = self.geoms[i].below if i < len(self.geoms) else None
            if gap is None:
                self.missing.add(self.cm.layers[i] if i < len(self.cm.layers) else str(i))
                return None
            total += round(gap.height / 1e6 * math.sqrt(gap.er_milli / 1000.0) / imp.C_MM_PER_FS)
        return total

    # ------------------------------------------------------------------ paths

    def path(self, path: CopperPath) -> PathDelay | None:
        """Delay of one copper path; None when a layer or gap of it is not described by the stack-up."""
        track = via = length = vias = 0
        unref: set[str] = set()
        seen: set[str] = set()
        widths = _step_widths(path)
        for k, s in enumerate(path.steps):
            if s.kind in _COPPER_STEPS and s.layer >= 0 and widths[k] > 0:
                name = self.cm.layers[s.layer]
                got = self.fs_per_mm(name, widths[k])
                if got is None:
                    return None
                rate, referenced = got
                if not referenced:
                    unref.add(name)
                track += round(s.length / 1e6 * rate)
                length += s.length
            elif s.kind in ("via", "barrel"):
                la, lb = path.points[k].layer, path.points[k + 1].layer
                if la != lb:
                    v = self.via_fs(la, lb)
                    if v is None:
                        return None
                    via += v
                if s.kind == "via" and s.item not in seen:
                    seen.add(s.item)
                    vias += 1
        return PathDelay(track + via, track, via, length, vias, tuple(sorted(unref)))


_COPPER_STEPS: Final = frozenset({"track", "arc", "contact", "pad", "zone"})
"""Step kinds that are copper along the layer. Joints between an arc and a track (``contact``) and straight
traversals of a pad or zone island count as length in the length rules, so they count here too, at the
width of the nearest track or arc of the path."""


def _step_widths(path: CopperPath) -> list[int]:
    """Width of each step: its own for a track or arc, else that of the nearest earlier (else later) one."""
    own = [s.width if s.kind in ("track", "arc") else 0 for s in path.steps]
    out = list(own)
    last = 0
    for i, w in enumerate(own):
        last = w if w > 0 else last
        out[i] = w if w > 0 else last
    nxt = 0
    for i in range(len(own) - 1, -1, -1):
        nxt = own[i] if own[i] > 0 else nxt
        if out[i] == 0:
            out[i] = nxt
    return out


def model_of(
    ctx: RuleContext,
    plane: frozenset[str],
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
) -> CopperModel:
    """The run's shared copper model, or a fresh one with the plane nets of the facts."""
    cm = ctx.copper
    if isinstance(cm, CopperModel):
        return cm
    return CopperModel(static, placement, routing, plane_nets=plane)
