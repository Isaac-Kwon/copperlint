"""Small helpers shared by the pour-copper rules (ISLAND, PLANE-FRAG). Pure: reads the copper model only."""

from __future__ import annotations

from fractions import Fraction

from copperlint.copper import CopperModel, IslandRef
from copperlint.copper.kernels import Pt
from copperlint.core.model import BoardStatic, Placement
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _return_common as rc


def model_of(ctx: RuleContext, static: BoardStatic, placement: Placement, routing: object) -> CopperModel:
    """The shared copper model of the run, else a fresh one."""
    from copperlint.core.model import Routing

    assert isinstance(routing, Routing)
    if isinstance(ctx.copper, CopperModel):
        return ctx.copper
    return CopperModel(static, placement, routing, plane_nets=rc.plane_nets(ctx, static))


def zone_key(cm: CopperModel, isl: IslandRef) -> str:
    """Identity of the zone of an island that does not depend on file order when the file gives a uuid."""
    return cm.routing.zones[isl.zone].uuid or f"Z{isl.zone}"


def island_key(cm: CopperModel, isl: IslandRef) -> str:
    """``<zone>:<ring index>``, the discriminator part that names one filled piece."""
    return f"{zone_key(cm, isl)}:{isl.ring_index}"


def corner(isl: IslandRef) -> Pt:
    """The lowest-left vertex of the piece: a real point of its boundary that moves with the board."""
    return min(isl.ring.pts)


def area_nm2(isl: IslandRef) -> int:
    """Area of the piece in nm2 (the stored value is doubled)."""
    return isl.area2 // 2


def mm2_to_nm2(mm2: float) -> int:
    """Square millimetres to nm2, exact for any decimal the user typed."""
    return round(Fraction(str(mm2)) * mm_to_nm(1) ** 2)


def side_of(cm: CopperModel, layer: int) -> str | None:
    return "top" if layer == 0 else "bottom" if layer == len(cm.layers) - 1 else None
