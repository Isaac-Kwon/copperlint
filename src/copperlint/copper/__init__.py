"""Copper connectivity model shared by the routing-stage rules. Pure: no KiCad, network or file writes.

``CopperModel(static, placement, routing)`` indexes the copper of a routed board; ``model.net(name)`` gives
the connectivity graph of one net (built on first use, queries cached).

Graph. Nodes lie on one copper layer: pad centres, track and arc vertices, via barrels (one node per layer
of the span, joined by vertical edges of weight ``|z_a - z_b|``), and junctions where copper touches
copper. Same-net copper whose shapes overlap (touching counts) is connected, which matches KiCad
connectivity: a track end inside a pad, a track end on the side of another track, a via disc on a track, a
pad or a filled zone piece. Pads and zone islands are areas: any two attachment points of an area are joined
by a straight traversal (weight = straight distance). Thermal and solid zone links are recorded per member
(``Area.link_modes``) from the pad's own mode, else the zone's.

Geometry is exact: integer / ``Fraction`` arithmetic, the one rounding is half to even (distances: nearest
nm). Ids of nodes come from file identity (uuid, else index), never from coordinates, and every tie is
broken by id, so results do not change when the board is translated or the file order is permuted (up to
exact ties between genuinely equal routes).

Decisions where the model had to choose.
* Pads attach to a graph only through their own layers: ``*.Cu`` is every copper layer, a bottom part's
  ``F.Cu`` pad is on ``B.Cu``; non-plated pads are ignored. A through-hole pad is one node per layer joined
  by ``barrel`` edges of the layer height, like a via.
* A track end inside a pad joins there; a piece that only crosses or grazes a pad joins at the foot of the
  pad centre. A track end inside another track's copper (T junction, collinear overlap, shared end) joins at
  its foot on that track, which is split there; pieces that only cross or touch by their round ends join at
  their closest pair (one contact edge). Pieces of one arc are not tested against each other.
* Pad and island traversal is straight, rounded to the nearest nm, so a path may cut a corner inside a pad
  or a pour by a few hundred nm against the centre line (never inside a track).
* Path length = sum of step weights: track and arc chord lengths, via and barrel heights, contact gaps and
  traversals. Arc length is the sum of the chords of the flattened arc (1 um sagitta).
* Zones: every filled polygon of a non-teardrop zone is an island (a fractured ring with its holes is one
  island, even-odd inside test). A pad joins an island when their shapes touch and the effective mode (the
  pad's own, else the zone's) is not ``none`` (nor ``tht_only`` for an SMD pad); the mode is kept as
  ``thermal`` or ``solid`` on the link. Vias and tracks join islands by overlap. Two islands never join by
  overlap alone. Hatched fills are islands for connectivity but their layer is ``ref_unknown``.
  A zone with no fill that the file does not call filled makes its layer ``ref_unknown`` too; a zone the
  file calls filled but that holds no polygons is no copper.
* Teardrop zones are never islands or planes; their fills count as same-net copper for contact widths.
* Plane nets default to ``Net.plane_net`` and can be passed in (facts decide in the rules).
* Reference planes: adjacent copper layers in stack order (one for an outer layer, two for an inner one); a
  layer qualifies when its plane area is at least the minimum share of the outline area and its plane zones
  are filled and not hatched. Cover of a segment is the union over qualifying layers.
* Routing state of a net: ``fully_connected`` (all pads in one component), ``partly_connected``,
  ``unrouted`` (no two pads share copper), ``single_pad``, ``no_pads``.

Not modelled: refilling zones, thermal spoke geometry beyond what the stored fill shows, teardrops as
connection (they only add copper), copper thickness and resistance (the rules compute those from widths,
lengths and layer data), back-drilling, via-in-pad plating, solder-mask, keepouts.

Layer heights. ``z`` of a copper layer is the distance of its mid-plane below the top layer's mid-plane.
Without a stack-up in the file (or with unknown dielectric thickness) the copper layers are spaced equally
over the board thickness and ``CopperModel.z_default`` is True.
"""

from copperlint.copper.arcs import flatten_arc, polyline_length
from copperlint.copper.graph import NetGraph
from copperlint.copper.kernels import (
    Capsule,
    GridIndex,
    Ring,
    area_vector_3d,
    capsule_polygon_overlap,
    capsules_overlap,
    closest_points,
    point_segment_dist2,
    polyline_covered_length,
    segment_covered_intervals,
    segment_polygon_intervals,
    segment_segment_dist2,
    vector_area_magnitude,
)
from copperlint.copper.model import CopperModel
from copperlint.copper.values import (
    Area,
    Branch,
    CopperPath,
    CoverInterval,
    Edge,
    IslandRef,
    LoopHop,
    LoopResult,
    MissingLink,
    NetComponent,
    PadCopper,
    PadRef,
    PathPoint,
    RefProfile,
    Step,
    ViaStub,
    WidestPath,
)

__all__ = [
    "Area",
    "Branch",
    "Capsule",
    "CopperModel",
    "CopperPath",
    "CoverInterval",
    "Edge",
    "GridIndex",
    "IslandRef",
    "LoopHop",
    "LoopResult",
    "MissingLink",
    "NetComponent",
    "NetGraph",
    "PadCopper",
    "PadRef",
    "PathPoint",
    "RefProfile",
    "Ring",
    "Step",
    "ViaStub",
    "WidestPath",
    "area_vector_3d",
    "capsule_polygon_overlap",
    "capsules_overlap",
    "closest_points",
    "flatten_arc",
    "point_segment_dist2",
    "polyline_covered_length",
    "polyline_length",
    "segment_covered_intervals",
    "segment_polygon_intervals",
    "segment_segment_dist2",
    "vector_area_magnitude",
]
