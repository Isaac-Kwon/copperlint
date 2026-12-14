"""Core board model: immutable types, canonical serialisation and state hashes. No I/O.

Coordinate frames
-----------------
* **Board-local frame**: KiCad board coordinates (x right, y down, nm) minus ``BoardStatic.origin``.
  ``Placement``, ``Routing``, rule areas and the outline live here.
* **Footprint frame**: footprint-local, *as seen from the top side with the footprint unrotated* (the
  library view). Pads, courtyards and pad angles of ``Footprint`` live here, whatever side the part is on;
  a reader un-mirrors bottom-side footprints into this frame. The mapping to the board-local frame is
  ``p_board = (x, y) + R(rot) . M(side) . p_fp`` with ``M(TOP) = identity``, ``M(BOTTOM) = (x, -y)`` and
  ``R(a) . (u, v) = (u cos a + v sin a, -u sin a + v cos a)`` (counter-clockwise on screen, y down).
  The absolute pad angle is ``rot + pad.angle`` on top and ``rot - pad.angle`` on the bottom.
* Layer names in the footprint frame are top-side names (``F.Cu``); a bottom part's pads are on ``B.Cu``.

Identity
--------
A component's ``key`` is its symbol path (``/<sheet uuid>/.../<symbol uuid>``) when it has one, else
``fp:<footprint uuid>`` for board-only items. The reference designator is a display alias only.

Hashes
------
All hashes are ``"sha256:" + hex`` over ``canonical_json`` bytes. The model holds integers and strings
only; a float anywhere in a hashed model object raises ``TypeError``. Documents (intent, fab) may hold
floats; ``document_hash`` encodes them with Python's shortest round-trip ``repr``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from enum import Enum, IntEnum, StrEnum
from functools import cached_property
from typing import Any, Final, Literal, TypeAlias

import numpy as np
from numpy.typing import ArrayLike, NDArray

from copperlint.core.units import FULL_TURN_MDEG, MilliDeg, Nm, check_coords, coord

Point: TypeAlias = tuple[Nm, Nm]

ZoneConnect: TypeAlias = Literal["thermal", "solid", "tht_only", "none"]
"""How a zone joins pads of its net: thermal spokes, solid, through-hole pads only, or not at all."""
PadZoneConnect: TypeAlias = Literal["inherit", "none", "thermal", "solid", "tht_only"]
"""Per-pad override of the zone's connection mode; ``inherit`` follows the zone."""

HASH_PREFIX: Final = "sha256:"
_HASH_RE: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
_SYMBOL_PATH_RE: Final = re.compile(r"^(/[0-9A-Za-z-]+)+$")


# --------------------------------------------------------------------------- enums


class Side(IntEnum):
    TOP = 0
    BOTTOM = 1


class PadKind(StrEnum):
    SMD = "smd"
    THT = "thru_hole"
    NPTH = "np_thru_hole"
    CONNECT = "connect"


class PadShape(StrEnum):
    CIRCLE = "circle"
    RECT = "rect"
    OVAL = "oval"
    TRAPEZOID = "trapezoid"
    ROUNDRECT = "roundrect"
    CHAMFERED_RECT = "chamfered_rect"
    CUSTOM = "custom"


class ViaKind(StrEnum):
    THROUGH = "through"
    BLIND_BURIED = "blind_buried"
    MICRO = "micro"


# --------------------------------------------------------------------------- helpers


def _point(p: Sequence[int]) -> Point:
    if len(p) != 2:
        raise ValueError(f"point needs 2 coordinates, got {len(p)}")
    return (coord(p[0]), coord(p[1]))


def _positive(v: int, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise ValueError(f"{what} must be a positive int, got {v!r}")
    return v


def _size(s: Sequence[int], what: str) -> tuple[Nm, Nm]:
    if len(s) != 2:
        raise ValueError(f"{what} needs 2 values")
    return (_positive(s[0], what), _positive(s[1], what))


def _angle(a: int) -> MilliDeg:
    if isinstance(a, bool) or not isinstance(a, int) or not 0 <= a < FULL_TURN_MDEG:
        raise ValueError(f"angle must be an int in [0, {FULL_TURN_MDEG}), got {a!r}")
    return a


def _sorted_unique(items: Sequence[str], what: str) -> None:
    if list(items) != sorted(set(items)):
        raise ValueError(f"{what} must be sorted and unique")


def _frozen_array(values: ArrayLike, dtype: type[np.generic]) -> NDArray[Any]:
    arr = np.array(values, dtype=dtype, copy=True)
    arr.setflags(write=False)
    return arr


# --------------------------------------------------------------------------- geometry values


@dataclass(frozen=True, slots=True, eq=False)
class Polygon:
    """Simple closed ring of integer points, shape ``(n, 2)``, n >= 3, last point != first point.

    Winding is not normalised; geometry code must accept either. Fractured zone fills (one ring with
    zero-width bridges to holes) are valid ``Polygon`` values.
    """

    pts: NDArray[np.int64]

    def __post_init__(self) -> None:
        arr = check_coords(self.pts)
        if arr.ndim != 2 or arr.shape[1] != 2 or arr.shape[0] < 3:
            raise ValueError(f"polygon needs shape (n>=3, 2), got {arr.shape}")
        if np.array_equal(arr[0], arr[-1]):
            raise ValueError("polygon ring must not repeat its first point")
        object.__setattr__(self, "pts", _frozen_array(arr, np.int64))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Polygon) and np.array_equal(self.pts, other.pts)

    def __hash__(self) -> int:
        return hash(self.pts.tobytes())

    def __len__(self) -> int:
        return int(self.pts.shape[0])


@dataclass(frozen=True, slots=True)
class Outline:
    """Board outline (Edge.Cuts) in the board-local frame: outer ring plus cut-outs."""

    outer: Polygon
    holes: tuple[Polygon, ...] = ()


# --------------------------------------------------------------------------- static board


@dataclass(frozen=True, slots=True)
class Pad:
    """A pad in the footprint frame (top-side library view)."""

    number: str
    """Pad number as in the file; ``""`` for unnumbered mechanical pads."""
    kind: PadKind
    shape: PadShape
    at: Point
    angle: MilliDeg
    """Rotation relative to the footprint, footprint frame, normalised."""
    size: tuple[Nm, Nm]
    layers: tuple[str, ...]
    """Top-side layer names (``F.Cu``, ``*.Cu``, ``F.Mask``), sorted."""
    net: str | None = None
    pinfunction: str | None = None
    pintype: str | None = None
    drill: tuple[Nm, Nm] | None = None
    """Hole size (x, y); circular holes have x == y."""
    roundrect_ratio_ppm: int = 0
    """Corner radius / min(size) in parts per million (roundrect, chamfered_rect)."""
    primitives: tuple[Polygon, ...] = ()
    """Custom pad polygon primitives, pad-local frame of the top-side library view (as ``at``)."""
    uuid: str | None = None
    zone_connect: PadZoneConnect = "inherit"
    """Pad override of the zone connection mode (file: 0 none, 1 thermal, 2 solid, 3 THT only)."""
    thermal_bridge_width: Nm | None = None
    """Pad override of the thermal spoke width; None = inherit from the zone."""
    thermal_gap: Nm | None = None
    """Pad override of the thermal gap; None = inherit from the zone."""
    die_length: Nm | None = None
    """Length inside the package from die to pad (``(die_length)``); None = not given."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "at", _point(self.at))
        _angle(self.angle)
        if self.zone_connect not in ("inherit", "none", "thermal", "solid", "tht_only"):
            raise ValueError(f"bad pad zone_connect {self.zone_connect!r}")
        for name in ("thermal_bridge_width", "thermal_gap"):
            v = getattr(self, name)
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
                raise ValueError(f"pad {name} must be a non-negative int or None, got {v!r}")
        if self.die_length is not None and (
            isinstance(self.die_length, bool) or not isinstance(self.die_length, int) or self.die_length < 0
        ):
            raise ValueError(f"die_length must be a non-negative int or None, got {self.die_length!r}")
        object.__setattr__(self, "size", _size(self.size, "pad size"))
        if self.drill is not None:
            object.__setattr__(self, "drill", _size(self.drill, "drill"))
        object.__setattr__(self, "layers", tuple(self.layers))
        _sorted_unique(self.layers, "pad layers")
        if not 0 <= self.roundrect_ratio_ppm <= 500_000:
            raise ValueError("roundrect_ratio_ppm must be in [0, 500000]")


@dataclass(frozen=True, slots=True)
class Footprint:
    """A placed component's static part. Geometry in the footprint frame."""

    ref: str
    fp_uuid: str
    lib_id: str
    pads: tuple[Pad, ...]
    courtyard_mount: tuple[Polygon, ...] = ()
    """Courtyard on the side the part is mounted on (F.CrtYd in the library view)."""
    courtyard_opposite: tuple[Polygon, ...] = ()
    """Courtyard on the opposite side (B.CrtYd in the library view), e.g. THT pins."""
    symbol_path: str | None = None
    package_class: str = "unknown"
    height: Nm | None = None
    fields: tuple[tuple[str, str], ...] = ()
    """Footprint properties ``(name, value)``, sorted by name, unique names."""
    attributes: tuple[str, ...] = ()
    """KiCad attributes (``smd``, ``through_hole``, ``board_only``, ``dnp``, ...), sorted."""
    model_path: str | None = None
    """First 3D model path as written in the file (variables unexpanded)."""
    edge_tab: tuple[Point, ...] | None = field(default=None, metadata={"omit_if_none": True})
    """Open Edge.Cuts chain the footprint carries (an edge connector's finger tab), footprint frame, in
    chain order; its two ends belong on the board edge and the chain bulges out of the board. ``None`` for
    a part without one; left out of the canonical form then, so other boards keep their hashes."""

    def __post_init__(self) -> None:
        if not self.fp_uuid:
            raise ValueError("fp_uuid is required")
        if self.edge_tab is not None:
            if len(self.edge_tab) < 3:
                raise ValueError("an edge tab needs at least 3 points")
            object.__setattr__(self, "edge_tab", tuple(_point(p) for p in self.edge_tab))
        if self.symbol_path is not None and not _SYMBOL_PATH_RE.match(self.symbol_path):
            raise ValueError(f"bad symbol path {self.symbol_path!r}")
        if self.height is not None:
            _positive(self.height, "height")
        _sorted_unique([k for k, _ in self.fields], "footprint field names")
        _sorted_unique(self.attributes, "footprint attributes")

    @property
    def key(self) -> str:
        """Stable identity: symbol path, else ``fp:<uuid>``."""
        return self.symbol_path if self.symbol_path is not None else f"fp:{self.fp_uuid}"

    def field(self, name: str) -> str | None:
        for k, v in self.fields:
            if k == name:
                return v
        return None


@dataclass(frozen=True, slots=True)
class Net:
    name: str
    net_class: str = "Default"
    plane_net: bool = False
    """Ground / supply net routed as a plane; excluded from HPWL and crossings."""


@dataclass(frozen=True, slots=True)
class RuleArea:
    """Board-level keepout / rule area, board-local frame."""

    name: str
    layers: tuple[str, ...]
    polygon: Polygon
    forbids: tuple[str, ...]
    """Sorted subset of ``footprints``, ``tracks``, ``vias``, ``pads``, ``copperpour``."""
    uuid: str | None = None

    def __post_init__(self) -> None:
        _sorted_unique(self.layers, "rule area layers")
        _sorted_unique(self.forbids, "rule area forbids")
        allowed = {"footprints", "tracks", "vias", "pads", "copperpour"}
        if not set(self.forbids) <= allowed:
            raise ValueError(f"unknown rule area items {set(self.forbids) - allowed}")


@dataclass(frozen=True, slots=True)
class StackLayer:
    name: str
    kind: str
    """``copper``, ``core``, ``prepreg``, ``soldermask``, ``silkscreen`` or ``solderpaste``."""
    thickness: Nm | None = None
    material: str | None = None
    epsilon_r_milli: int | None = None
    """Relative permittivity x 1000."""
    usage: str | None = None
    """Copper layers only: ``signal``, ``power``, ``mixed`` or ``jumper``; None = unknown."""


@dataclass(frozen=True, slots=True)
class StackUp:
    layers: tuple[StackLayer, ...]
    """Top to bottom."""
    board_thickness: Nm
    from_file: bool = False
    """True when the file has a ``(stackup)`` section; False when the reader synthesised the layer list."""

    def __post_init__(self) -> None:
        _positive(self.board_thickness, "board thickness")

    @property
    def copper_layers(self) -> tuple[str, ...]:
        return tuple(layer.name for layer in self.layers if layer.kind == "copper")


@dataclass(frozen=True, slots=True)
class CopperArt:
    """A copper or ``Margin`` graphic, or one primitive of a custom pad: a chain of points with a stroke
    width, a region when ``filled``. Footprint art is in the footprint frame, board art board-local."""

    footprint: str | None
    """``Footprint.key``; None for a graphic of the board."""
    pad: int | None
    """Index of the custom pad it is a primitive of."""
    layers: tuple[str, ...]
    points: tuple[Point, ...]
    width: Nm
    filled: bool
    net: str | None = None


@dataclass(frozen=True, slots=True)
class LocalClearance:
    """A ``(clearance ...)`` override of a pad, its own or its footprint's."""

    footprint: str
    pad: int
    clearance: Nm


@dataclass(frozen=True)
class BoardStatic:
    """Everything a placement move does not change. Footprints sorted by ``key``, nets by name."""

    footprints: tuple[Footprint, ...]
    nets: tuple[Net, ...]
    stackup: StackUp
    rule_areas: tuple[RuleArea, ...] = ()
    origin: Point = (0, 0)
    """KiCad board coordinates of the local origin; board-local = file - origin."""
    grid_origin: Point | None = field(default=None, metadata={"omit_if_none": True})
    """The board file's grid origin in KiCad board coordinates (not board-local); ``None`` if absent.
    Left out of the canonical form when ``None``, so boards without one keep their hashes."""
    copper_art: tuple[CopperArt, ...] = field(default=(), metadata={"unhashed": True})
    """Obstacles for new copper only; no lint rule reads it, so it is not part of the hashes."""
    local_clearances: tuple[LocalClearance, ...] = field(default=(), metadata={"unhashed": True})

    def __post_init__(self) -> None:
        object.__setattr__(self, "origin", _point(self.origin))
        if self.grid_origin is not None:
            object.__setattr__(self, "grid_origin", _point(self.grid_origin))
        keys = [fp.key for fp in self.footprints]
        _sorted_unique(keys, "footprint keys")
        names = [n.name for n in self.nets]
        _sorted_unique(names, "net names")
        known = set(names)
        for fp in self.footprints:
            for pad in fp.pads:
                if pad.net is not None and pad.net not in known:
                    raise ValueError(f"{fp.ref} pad {pad.number}: unknown net {pad.net!r}")

    @cached_property
    def index(self) -> Mapping[str, int]:
        """``key -> row`` in ``Placement`` arrays."""
        return {fp.key: i for i, fp in enumerate(self.footprints)}

    @cached_property
    def net_index(self) -> Mapping[str, int]:
        return {n.name: i for i, n in enumerate(self.nets)}


# --------------------------------------------------------------------------- dynamic state


@dataclass(frozen=True, slots=True, eq=False)
class Placement:
    """Per-footprint pose as arrays, row i = ``BoardStatic.footprints[i]``, plus the outline.

    ``x``, ``y``: footprint origin, board-local nm. ``rot``: millidegrees in [0, 360000).
    ``side``: 0 top / 1 bottom (``Side``). ``locked``: locked in KiCad. Arrays are read-only copies.
    """

    x: NDArray[np.int64]
    y: NDArray[np.int64]
    rot: NDArray[np.int64]
    side: NDArray[np.int8]
    locked: NDArray[np.bool_]
    outline: Outline

    def __post_init__(self) -> None:
        x = check_coords(self.x)
        y = check_coords(self.y)
        rot = check_coords(self.rot)
        side = np.asarray(self.side)
        locked = np.asarray(self.locked)
        n = x.shape[0] if x.ndim == 1 else -1
        for name, arr in (("x", x), ("y", y), ("rot", rot), ("side", side), ("locked", locked)):
            if arr.ndim != 1 or arr.shape[0] != n:
                raise ValueError(f"{name} must be 1-D with the length of x")
        if n and (int(rot.min()) < 0 or int(rot.max()) >= FULL_TURN_MDEG):
            raise ValueError("rot must lie in [0, 360000)")
        if side.dtype == np.bool_ or (n and not np.isin(side, (0, 1)).all()):
            raise ValueError("side must hold 0 (top) or 1 (bottom)")
        if locked.dtype != np.bool_:
            raise TypeError("locked must be a bool array")
        object.__setattr__(self, "x", _frozen_array(x, np.int64))
        object.__setattr__(self, "y", _frozen_array(y, np.int64))
        object.__setattr__(self, "rot", _frozen_array(rot, np.int64))
        object.__setattr__(self, "side", _frozen_array(side, np.int8))
        object.__setattr__(self, "locked", _frozen_array(locked, np.bool_))

    @property
    def n(self) -> int:
        return int(self.x.shape[0])

    def with_pose(
        self,
        i: int,
        *,
        x: Nm | None = None,
        y: Nm | None = None,
        rot: MilliDeg | None = None,
        side: Side | None = None,
    ) -> Placement:
        """New placement with row ``i`` changed. Lock checks belong to the caller."""
        arrays = {k: getattr(self, k).copy() for k in ("x", "y", "rot", "side")}
        for k, v in (("x", x), ("y", y), ("rot", rot), ("side", side)):
            if v is not None:
                arrays[k][i] = int(v)
        return Placement(**arrays, locked=self.locked, outline=self.outline)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Placement) and canonical_json(self) == canonical_json(other)

    def __hash__(self) -> int:
        return hash(canonical_json(self))


@dataclass(frozen=True, slots=True)
class Track:
    start: Point
    end: Point
    width: Nm
    layer: str
    net: str | None = None
    uuid: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", _point(self.start))
        object.__setattr__(self, "end", _point(self.end))
        _positive(self.width, "track width")


@dataclass(frozen=True, slots=True)
class Arc:
    start: Point
    mid: Point
    end: Point
    width: Nm
    layer: str
    net: str | None = None
    uuid: str | None = None

    def __post_init__(self) -> None:
        for name in ("start", "mid", "end"):
            object.__setattr__(self, name, _point(getattr(self, name)))
        _positive(self.width, "arc width")


@dataclass(frozen=True, slots=True)
class Via:
    at: Point
    size: Nm
    drill: Nm
    layers: tuple[str, str]
    """(start layer, end layer)."""
    kind: ViaKind = ViaKind.THROUGH
    net: str | None = None
    uuid: str | None = None
    filling: bool | None = None
    """Hole filled with resin or paste (IPC-4761 type VII); None = token absent (older file)."""
    capping: bool | None = None
    """Filled hole capped with copper; None = token absent."""
    plugging: tuple[bool, bool] | None = None
    """Hole plugged on (front, back); None = token absent."""
    covering: tuple[bool, bool] | None = None
    """Via covered with solder mask on (front, back); None = token absent."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "at", _point(self.at))
        _positive(self.size, "via size")
        for name in ("plugging", "covering"):
            v = getattr(self, name)
            if v is not None:
                if len(v) != 2:
                    raise ValueError(f"via {name} needs (front, back)")
                object.__setattr__(self, name, (bool(v[0]), bool(v[1])))
        _positive(self.drill, "via drill")
        if self.drill >= self.size:
            raise ValueError("via drill must be smaller than its size")


@dataclass(frozen=True, slots=True)
class FilledPolygon:
    layer: str
    polygon: Polygon


@dataclass(frozen=True, slots=True)
class Zone:
    """Copper zone: its outline and the fill as last computed by KiCad (not refilled by copperlint)."""

    layers: tuple[str, ...]
    outline: Polygon
    filled: tuple[FilledPolygon, ...] = ()
    net: str | None = None
    name: str = ""
    priority: int = 0
    uuid: str | None = None
    is_filled: bool = False
    """The file says the zone is filled (``(fill yes ...)``); ``filled`` may still be empty."""
    hatched: bool = False
    """Fill pattern is hatch (``(mode hatch)``), so ``filled`` is a grid and not a plane."""
    connect_pads: ZoneConnect = "thermal"
    """Pad connection mode: keyword absent = thermal, ``yes`` = solid, ``thru_hole_only``, ``no``."""
    thermal_gap: Nm | None = None
    thermal_bridge_width: Nm | None = None
    """Thermal spoke width."""
    min_thickness: Nm | None = None
    teardrop: bool = False
    """The zone is a teardrop zone (``(attr (teardrop ...))``)."""

    def __post_init__(self) -> None:
        if self.connect_pads not in ("thermal", "solid", "tht_only", "none"):
            raise ValueError(f"bad zone connect_pads {self.connect_pads!r}")
        for name in ("thermal_gap", "thermal_bridge_width", "min_thickness"):
            v = getattr(self, name)
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
                raise ValueError(f"zone {name} must be a non-negative int or None, got {v!r}")


@dataclass(frozen=True, slots=True)
class Routing:
    """Copper as read from the board, board-local frame, in file order."""

    tracks: tuple[Track, ...] = ()
    arcs: tuple[Arc, ...] = ()
    vias: tuple[Via, ...] = ()
    zones: tuple[Zone, ...] = ()


# --------------------------------------------------------------------------- canonical form and hashes


def _encode(obj: object, allow_float: bool) -> object:
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, Enum):
        return _encode(obj.value, allow_float)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        if not allow_float:
            raise TypeError("float in a hashed model object; use integer units")
        f = float(obj)
        if f != f or f in (float("inf"), float("-inf")):
            raise ValueError("non-finite float")
        return 0.0 if f == 0 else f
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        if obj.dtype.kind not in "biu":
            raise TypeError(f"array dtype {obj.dtype} not allowed in hashed objects")
        return obj.tolist()
    if is_dataclass(obj) and not isinstance(obj, type):
        out: dict[str, object] = {"@": type(obj).__name__}
        for f in fields(obj):
            value = getattr(obj, f.name)
            if f.metadata.get("unhashed") or (value is None and f.metadata.get("omit_if_none")):
                continue
            out[f.name] = _encode(value, allow_float)
        return out
    if isinstance(obj, Mapping):
        enc: dict[str, object] = {}
        for k, v in obj.items():
            if not isinstance(k, str):
                raise TypeError(f"mapping keys must be str, got {type(k).__name__}")
            enc[k] = _encode(v, allow_float)
        return enc
    if isinstance(obj, (list, tuple)):
        return [_encode(v, allow_float) for v in obj]
    raise TypeError(f"cannot canonicalise {type(obj).__name__}")


def canonical_json(obj: object, *, allow_float: bool = False) -> bytes:
    """Canonical bytes: sorted keys, no whitespace, ASCII, dataclasses tagged with ``"@": ClassName``."""
    return json.dumps(
        _encode(obj, allow_float),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def _digest(payload: bytes) -> str:
    return HASH_PREFIX + hashlib.sha256(payload).hexdigest()


def _check_hash(h: str, what: str) -> str:
    if not isinstance(h, str) or not _HASH_RE.match(h):
        raise ValueError(f"{what} must look like 'sha256:<64 hex>', got {h!r}")
    return h


def static_hash(static: BoardStatic) -> str:
    return _digest(canonical_json({"kind": "copperlint/static@0", "static": static}))


def routing_hash(routing: Routing) -> str:
    return _digest(canonical_json({"kind": "copperlint/routing@0", "routing": routing}))


def document_hash(doc: Mapping[str, Any], *, exclude: Sequence[str] = ()) -> str:
    """Hash of a parsed JSON/YAML document (intent, fab), ignoring top-level keys in ``exclude``."""
    body = {k: v for k, v in doc.items() if k not in exclude}
    return _digest(canonical_json(body, allow_float=True))


INTENT_UNHASHED_KEYS: Final = ("attestations",)
"""Attestations record a state hash, so they cannot be part of it; they are hashed separately."""


def intent_hash(intent_doc: Mapping[str, Any]) -> str:
    return document_hash(intent_doc, exclude=INTENT_UNHASHED_KEYS)


def attestations_hash(intent_doc: Mapping[str, Any]) -> str:
    return _digest(canonical_json({"attestations": intent_doc.get("attestations", [])}, allow_float=True))


def fab_hash(fab_doc: Mapping[str, Any]) -> str:
    return document_hash(fab_doc)


EMPTY_ROUTING_HASH: Final = routing_hash(Routing())


def state_hash(
    static_hash: str,
    placement: Placement,
    intent_hash: str,
    fab_hash: str,
    ruleset: str,
    routing_hash: str = EMPTY_ROUTING_HASH,
) -> str:
    """Identity of a lint input state. Same state hash => byte-identical report body (given the same
    attestations). ``ruleset`` is the ruleset version string."""
    if not isinstance(ruleset, str) or not ruleset:
        raise ValueError("ruleset must be a non-empty version string")
    if not isinstance(placement, Placement):
        raise TypeError("placement must be a Placement")
    payload = {
        "kind": "copperlint/state@0",
        "static": _check_hash(static_hash, "static_hash"),
        "placement": placement,
        "routing": _check_hash(routing_hash, "routing_hash"),
        "intent": _check_hash(intent_hash, "intent_hash"),
        "fab": _check_hash(fab_hash, "fab_hash"),
        "ruleset": ruleset,
    }
    return _digest(canonical_json(payload))


__all__ = [
    "EMPTY_ROUTING_HASH",
    "HASH_PREFIX",
    "INTENT_UNHASHED_KEYS",
    "Arc",
    "BoardStatic",
    "FilledPolygon",
    "Footprint",
    "Net",
    "Outline",
    "Pad",
    "PadKind",
    "PadShape",
    "Placement",
    "Point",
    "Polygon",
    "Routing",
    "RuleArea",
    "Side",
    "StackLayer",
    "StackUp",
    "Track",
    "PadZoneConnect",
    "Via",
    "ViaKind",
    "Zone",
    "ZoneConnect",
    "attestations_hash",
    "canonical_json",
    "document_hash",
    "fab_hash",
    "intent_hash",
    "routing_hash",
    "state_hash",
    "static_hash",
]
