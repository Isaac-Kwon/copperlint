"""Value types of the copper model. Plain frozen dataclasses and named tuples, no behaviour."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import NamedTuple

from copperlint.copper.kernels import Pt, Ring
from copperlint.core.model import PadKind, Polygon
from copperlint.core.units import Nm

INF_WIDTH: int = 1 << 62
"""Width of copper that has no width limit (vias, pads, zone islands) in the widest-path search."""


class PadRef(NamedTuple):
    """A pad by position: footprint row in ``BoardStatic.footprints`` and pad index in ``Footprint.pads``."""

    fp: int
    pad: int


@dataclass(frozen=True, slots=True)
class PadCopper:
    """A pad's copper on the board."""

    ref: PadRef
    id: str
    """``P:<footprint key>:<pad index>``."""
    net: str | None
    kind: PadKind
    center: Pt
    layers: tuple[int, ...]
    """Copper layer indices (top to bottom) the pad is on."""
    polygon: Polygon
    ring: Ring
    zone_connect: str
    """The pad's own override: ``inherit``, ``none``, ``thermal``, ``solid`` or ``tht_only``."""
    smd: bool


@dataclass(frozen=True, slots=True)
class IslandRef:
    """One filled polygon of a zone: a connected piece of poured copper on one layer."""

    id: str
    """``Z:<zone index>:<layer name>:<ring index>``."""
    zone: int
    ring_index: int
    layer: int
    net: str | None
    polygon: Polygon
    ring: Ring
    hatched: bool
    connect_pads: str
    """The zone's pad connection mode (``thermal``, ``solid``, ``tht_only``, ``none``)."""
    area2: int
    """Doubled absolute area in nm2 (holes subtracted by the bridged ring)."""


class Edge(NamedTuple):
    """A copper edge between two graph nodes."""

    a: int
    b: int
    length: Nm
    """Weight in nm: track / arc chord length, via or barrel height ``|z_a - z_b|``, contact gap."""
    kind: str
    """``track``, ``arc``, ``via``, ``barrel`` (through-hole pad) or ``contact`` (copper touching copper)."""
    layer: int
    """Copper layer index, -1 for edges that span layers."""
    width: Nm
    """Track width, 0 when the edge has no width."""
    item: str
    """Id of the track, arc, via or pad the edge belongs to; empty for contacts."""


@dataclass(frozen=True, slots=True)
class Area:
    """Copper that is conducting over an area: a pad or a zone island. Every member node can reach every
    other member by a straight traversal (weight = straight distance)."""

    id: str
    kind: str
    """``pad`` or ``island``."""
    layer: int
    members: tuple[int, ...]
    link_modes: tuple[str, ...]
    """Per member for islands: ``solid``, ``thermal`` (pad joined by spokes) or ``via`` / ``track``;
    empty for pads."""


class Step(NamedTuple):
    """One hop of a path."""

    a: int
    b: int
    length: Nm
    kind: str
    """Edge kinds plus ``pad`` and ``zone`` for straight traversals of a pad or an island."""
    layer: int
    width: Nm
    item: str


@dataclass(frozen=True, slots=True)
class PathPoint:
    x: Nm
    y: Nm
    layer: int
    z: Nm


@dataclass(frozen=True, slots=True)
class CopperPath:
    """A path through the copper of one net."""

    net: str
    src: PadRef
    dst: PadRef
    nodes: tuple[int, ...]
    node_ids: tuple[str, ...]
    steps: tuple[Step, ...]
    points: tuple[PathPoint, ...]
    length: Nm
    """Sum of the step weights."""
    layers: tuple[int, ...]
    """Layers in visiting order, consecutive repeats removed."""
    via_count: int
    zone_traversals: int
    min_width: Nm | None
    """Narrowest track or arc on the path; ``None`` if the path has none."""

    @property
    def track_length(self) -> Nm:
        return sum(s.length for s in self.steps if s.kind in ("track", "arc"))


@dataclass(frozen=True, slots=True)
class WidestPath:
    path: CopperPath
    bottleneck: Nm | None
    """Maximin track width over all routes; ``None`` when the best route has no width-limited piece."""


@dataclass(frozen=True, slots=True)
class ViaStub:
    via: str
    """Via item id."""
    used: tuple[int, int]
    """Layer indices (entered, left) on the path."""
    length: Nm
    """Unused barrel length, per the stub formula of the stub rule."""


@dataclass(frozen=True, slots=True)
class Branch:
    """Copper hanging off a main path."""

    attach: tuple[int, ...]
    """Main-path nodes the subtree touches: one for a stub, several for a loop."""
    kind: str
    """``branch`` (ends at a pad), ``dead_end`` (ends in air or on a via) or ``loop``."""
    length: Nm
    """Longest straight-line-free path from the attachment node into the subtree (sum of step weights)."""
    end_node: int
    end_pad: PadRef | None
    nodes: tuple[int, ...]
    track_length: Nm
    """Total copper length of the subtree's tracks."""


@dataclass(frozen=True, slots=True)
class NetComponent:
    index: int
    pads: tuple[PadRef, ...]
    node_count: int
    track_length: Nm
    via_count: int
    layers: tuple[int, ...]
    has_island: bool


class MissingLink(NamedTuple):
    """A connection the net still needs: the closest pad pair of two components."""

    a: PadRef
    b: PadRef
    distance: Nm


@dataclass(frozen=True, slots=True)
class LoopHop:
    kind: str
    """``part`` (through a component), ``copper`` or ``unconnected``."""
    src: int
    dst: int
    net: str | None
    length: Nm


@dataclass(frozen=True, slots=True)
class LoopResult:
    points: tuple[tuple[int, int, int], ...]
    """Closed polygon vertices ``(x, y, z)`` in nm, duplicates removed."""
    hops: tuple[LoopHop, ...]
    complete: bool
    """Every hop is a part or copper hop."""
    area_vector2: tuple[int, int, int]
    area2: int
    """Magnitude of the vector area in nm2 (rounded half to even); 0 when not ``complete``."""


class CoverInterval(NamedTuple):
    """Part ``[t0, t1]`` of a segment that lies over one reference island."""

    layer: int
    island: str
    net: str | None
    t0: Fraction
    t1: Fraction


@dataclass(frozen=True, slots=True)
class RefProfile:
    """Reference-plane cover along a segment (``P = a + t (b - a)``, ``t`` in ``[0, 1]``)."""

    layer: int
    candidates: tuple[int, ...]
    """Adjacent copper layers considered as references (before the coverage filter)."""
    qualifying: tuple[int, ...]
    """Candidates with plane coverage at least the minimum and a known fill."""
    unknown: tuple[int, ...]
    """Candidates whose fill cannot be judged (hatched or unfilled plane zones)."""
    covers: tuple[CoverInterval, ...]
    covered: tuple[tuple[Fraction, Fraction], ...]
    """Union over qualifying layers, merged, sorted."""
    uncovered: tuple[tuple[Fraction, Fraction], ...]
    """Complement of ``covered`` in ``[0, 1]``."""
