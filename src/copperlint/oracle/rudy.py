"""RUDY congestion estimate: net bounding-box wire demand per grid tile against routing capacity.

For every routed net (two or more pins, not a plane net) the half-perimeter of its pin bounding box is
spread evenly over that box: a tile gets ``hpwl * overlap_area / box_area`` of wire length (nm). The box is
widened to at least one track pitch so aligned pins still claim a strip. Demand is weighted by the net's
own pitch against the base pitch, so wide classes use more room.

Capacity of a tile is ``sum over copper layers of (tile_area - pad_area_on_layer) / base_pitch``, the wire
length (nm) that fits when tracks lie one pitch apart. Tiles whose centre lies outside the outline are not
scored. Everything is integer arithmetic (floor division per net and tile); the only division to a ratio
happens in the final report, so the numbers do not depend on platform or summation order.

This estimates; it does not route. It is the cheap internal companion of the external router run.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Final

from copperlint.core.geometry import pad_box_on_board, pad_center_on_board, point_in
from copperlint.core.model import BoardStatic, Placement, Point
from copperlint.oracle.netclasses import DEFAULT_CLASS, NetClassRules, rules_for

DEFAULT_TILE_NM: Final = 2_000_000
MAX_TILES_PER_AXIS: Final = 160
MAX_GRID_TILES: Final = 2000


@dataclass(frozen=True, slots=True)
class RudyResult:
    tile_nm: int
    nx: int
    ny: int
    tiles: int
    """Scored tiles (centre inside the outline, capacity above zero)."""
    nets: int
    layers: int
    pitch_nm: int
    total_demand_nm: int
    total_capacity_nm: int
    total_overflow_nm: int
    overflow_tiles: int
    peak_overflow_nm: int
    p95_overflow_nm: int
    peak_utilisation: float
    p95_utilisation: float
    pads_outside: int = 0
    """Pads of routed nets whose centre lies outside the outline's bounding box. Their wire demand is
    clipped away, so a placement with parts off the board reads as less congested than it is."""

    def as_dict(self) -> dict[str, Any]:
        return {
            "tile_mm": self.tile_nm / 1_000_000,
            "grid": [self.nx, self.ny],
            "tiles": self.tiles,
            "nets": self.nets,
            "copper_layers": self.layers,
            "pitch_mm": self.pitch_nm / 1_000_000,
            "total_demand_mm": self.total_demand_nm / 1_000_000,
            "total_capacity_mm": self.total_capacity_nm / 1_000_000,
            "total_overflow_mm": self.total_overflow_nm / 1_000_000,
            "overflow_tiles": self.overflow_tiles,
            "peak_overflow_mm": self.peak_overflow_nm / 1_000_000,
            "p95_overflow_mm": self.p95_overflow_nm / 1_000_000,
            "peak_utilisation": round(self.peak_utilisation, 4),
            "p95_utilisation": round(self.p95_utilisation, 4),
            "pads_outside": self.pads_outside,
        }


def _nearest_rank(sorted_values: list[Any], q_num: int, q_den: int) -> Any:
    """Nearest-rank percentile ``q_num / q_den`` (ceil index, no float)."""
    n = len(sorted_values)
    if n == 0:
        return 0
    rank = -(-q_num * n // q_den)
    return sorted_values[max(0, min(n - 1, rank - 1))]


def _grid(lo: int, hi: int, tile: int) -> int:
    return max(1, -(-(hi - lo) // tile))


def rudy(
    static: BoardStatic,
    placement: Placement,
    *,
    net_classes: Mapping[str, NetClassRules] | None = None,
    plane_nets: Collection[str] = (),
    tile_nm: int = DEFAULT_TILE_NM,
) -> RudyResult:
    """RUDY demand, capacity and overflow of ``placement``. Pure, deterministic, integer arithmetic."""
    return _run(static, placement, net_classes, plane_nets, tile_nm)[0]


def rudy_grid(
    static: BoardStatic,
    placement: Placement,
    *,
    net_classes: Mapping[str, NetClassRules] | None = None,
    plane_nets: Collection[str] = (),
    tile_nm: int = DEFAULT_TILE_NM,
    max_tiles: int = MAX_GRID_TILES,
) -> dict[str, Any]:
    """Per-tile utilisation of ``placement`` for a heat picture.

    Returns ``{tile_mm, grid: [nx, ny], origin_mm: [x, y], peak_utilisation, util_permille}``;
    ``util_permille`` is row-major (index ``cy * nx + cx``, y growing downwards in the board-local frame),
    ``floor(1000 * demand / capacity)`` per tile, 0 for tiles that are not scored. The tile is doubled
    until the grid has at most ``max_tiles`` tiles. Same integers as ``rudy``: pure, deterministic.
    """
    tile = max(1, int(tile_nm))
    while True:
        res, util, x0, y0 = _run(static, placement, net_classes, plane_nets, tile)
        if res.nx * res.ny <= max_tiles:
            break
        tile = res.tile_nm * 2
    return {
        "tile_mm": res.tile_nm / 1_000_000,
        "grid": [res.nx, res.ny],
        "origin_mm": [x0 / 1_000_000, y0 / 1_000_000],
        "peak_utilisation": round(res.peak_utilisation, 4),
        "util_permille": util,
    }


def _run(
    static: BoardStatic,
    placement: Placement,
    net_classes: Mapping[str, NetClassRules] | None,
    plane_nets: Collection[str],
    tile_nm: int,
) -> tuple[RudyResult, list[int], int, int]:
    classes = dict(net_classes) if net_classes else {DEFAULT_CLASS: NetClassRules()}
    base = rules_for(classes, DEFAULT_CLASS).pitch
    copper = static.stackup.copper_layers or ("F.Cu", "B.Cu")
    n_layers = len(copper)
    planes = frozenset(plane_nets)
    ring = placement.outline.outer.pts
    x0, y0 = int(ring[:, 0].min()), int(ring[:, 1].min())
    x1, y1 = int(ring[:, 0].max()), int(ring[:, 1].max())
    tile = max(1, int(tile_nm))
    while _grid(x0, x1, tile) > MAX_TILES_PER_AXIS or _grid(y0, y1, tile) > MAX_TILES_PER_AXIS:
        tile *= 2
    nx, ny = _grid(x0, x1, tile), _grid(y0, y1, tile)

    pins: dict[str, list[Point]] = defaultdict(list)
    outside = 0
    blocked = [0] * (nx * ny)  # pad area summed over layers, nm^2
    for i, fp in enumerate(static.footprints):
        x, y, rot, side = (
            int(placement.x[i]),
            int(placement.y[i]),
            int(placement.rot[i]),
            int(placement.side[i]),
        )
        for pad in fp.pads:
            if pad.net is not None and pad.net not in planes:
                c = pad_center_on_board(pad, x, y, rot, side)
                pins[pad.net].append(c)
                outside += not (x0 <= c[0] <= x1 and y0 <= c[1] <= y1)
            if not any(layer.endswith(".Cu") for layer in pad.layers):
                continue
            box = pad_box_on_board(pad, x, y, rot, side).pts
            bx0, bx1 = int(box[:, 0].min()), int(box[:, 0].max())
            by0, by1 = int(box[:, 1].min()), int(box[:, 1].max())
            through = "*.Cu" in pad.layers
            weight = n_layers if through else 1
            for cx in range(max(0, (bx0 - x0) // tile), min(nx - 1, (bx1 - x0) // tile) + 1):
                ox = min(bx1, x0 + (cx + 1) * tile) - max(bx0, x0 + cx * tile)
                if ox <= 0:
                    continue
                for cy in range(max(0, (by0 - y0) // tile), min(ny - 1, (by1 - y0) // tile) + 1):
                    oy = min(by1, y0 + (cy + 1) * tile) - max(by0, y0 + cy * tile)
                    if oy > 0:
                        blocked[cy * nx + cx] += weight * ox * oy

    demand = [0] * (nx * ny)
    net_class_of = {n.name: n.net_class for n in static.nets}
    n_nets = 0
    for name in sorted(pins):
        pts = pins[name]
        if len(pts) < 2:
            continue
        n_nets += 1
        pitch = rules_for(classes, net_class_of.get(name, DEFAULT_CLASS)).pitch
        bx0, bx1 = min(p[0] for p in pts), max(p[0] for p in pts)
        by0, by1 = min(p[1] for p in pts), max(p[1] for p in pts)
        hpwl = (bx1 - bx0) + (by1 - by0)
        if bx1 - bx0 < base:
            mid = (bx0 + bx1) // 2
            bx0, bx1 = mid - base // 2, mid - base // 2 + base
        if by1 - by0 < base:
            mid = (by0 + by1) // 2
            by0, by1 = mid - base // 2, mid - base // 2 + base
        area = (bx1 - bx0) * (by1 - by0)
        weight_num = hpwl * pitch
        for cx in range(max(0, (bx0 - x0) // tile), min(nx - 1, (bx1 - x0) // tile) + 1):
            ox = min(bx1, x0 + (cx + 1) * tile) - max(bx0, x0 + cx * tile)
            if ox <= 0:
                continue
            for cy in range(max(0, (by0 - y0) // tile), min(ny - 1, (by1 - y0) // tile) + 1):
                oy = min(by1, y0 + (cy + 1) * tile) - max(by0, y0 + cy * tile)
                if oy > 0:
                    demand[cy * nx + cx] += weight_num * ox * oy // (area * base)

    outer = placement.outline.outer
    holes = placement.outline.holes
    total_demand = total_cap = total_over = over_tiles = scored = 0
    overflows: list[int] = []
    utils: list[Fraction] = []
    permille = [0] * (nx * ny)
    for cy in range(ny):
        for cx in range(nx):
            tx0, ty0 = x0 + cx * tile, y0 + cy * tile
            tw, th = min(x1, tx0 + tile) - tx0, min(y1, ty0 + tile) - ty0
            c = (tx0 + tw // 2, ty0 + th // 2)
            if point_in(c, outer) < 0 or any(point_in(c, h) >= 0 for h in holes):
                continue
            cap = max(0, n_layers * tw * th - blocked[cy * nx + cx]) // base
            if cap <= 0:
                continue
            d = demand[cy * nx + cx]
            scored += 1
            total_demand += d
            total_cap += cap
            over = max(0, d - cap)
            total_over += over
            over_tiles += over > 0
            overflows.append(over)
            utils.append(Fraction(d, cap))
            permille[cy * nx + cx] = d * 1000 // cap
    overflows.sort()
    utils.sort()
    result = RudyResult(
        tile_nm=tile,
        nx=nx,
        ny=ny,
        tiles=scored,
        nets=n_nets,
        layers=n_layers,
        pitch_nm=base,
        total_demand_nm=total_demand,
        total_capacity_nm=total_cap,
        total_overflow_nm=total_over,
        overflow_tiles=over_tiles,
        peak_overflow_nm=overflows[-1] if overflows else 0,
        p95_overflow_nm=_nearest_rank(overflows, 95, 100),
        peak_utilisation=float(utils[-1]) if utils else 0.0,
        p95_utilisation=float(_nearest_rank(utils, 95, 100)) if utils else 0.0,
        pads_outside=outside,
    )
    return result, permille, x0, y0
