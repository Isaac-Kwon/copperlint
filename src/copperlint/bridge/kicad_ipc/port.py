"""The live-KiCad bridge contract: value types, errors, write allowlists and two protocols.

``BridgePort`` is what the rest of copperlint uses to talk to an open board. Its one implementation is
``copperlint.bridge.kicad_ipc.bridge.Bridge``, which enforces every write rule and runs over a
``Backend``: ``KipyBackend`` (real KiCad over IPC) or ``FakeBackend`` (in memory, for tests). Backends
are raw and unguarded; nothing outside this package may call one directly.

Write rules enforced by ``Bridge`` (refusals raise ``Refused`` before anything reaches KiCad):

* Footprints: only position, rotation and lock may change (side changes are refused: KiCad 10.0.8 does
  not undo a flip made inside a commit); a footprint locked in KiCad, or held by
  the caller (intent / macro / session locks), is never transformed; copperlint never unlocks.
* Overlay shapes: only on the overlay layer the user picked, which must be a user drawing layer and
  enabled on the board. Layers are never enabled, disabled or renamed.
* Rule areas: only named ``copperlint:<name>``, only on copper layers.
* Deletes: only items this bridge (or an earlier session, via ``adopt_created``) created, and only if the
  live item still looks like what was created.
* Actions: only the names in ``ACTION_ALLOWLIST`` (none of them opens a dialog).
* Files: ``save_copy`` never writes the open board or anything in its project folder.

Units: lengths are int nanometres and angles int millidegrees in KiCad's board frame (x right, y down,
absolute board coordinates, not the board-local frame of ``core.model``). This module imports nothing
outside the standard library so it also runs in KiCad's plugin Python.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Final, Protocol, TypeAlias

FULL_TURN_MDEG: Final = 360_000


class Side(IntEnum):
    TOP = 0
    BOTTOM = 1


# --------------------------------------------------------------------------- allowlists

ACTION_ALLOWLIST: Final = frozenset(
    {
        "common.Interactive.undo",
        "common.Interactive.redo",
        "common.Control.zoomFitScreen",
        "common.Control.zoomFitObjects",
        "common.Control.zoomFitSelection",
        "common.Control.centerSelection",
        "common.Control.zoomInCenter",
        "common.Control.zoomOutCenter",
        "common.Control.zoomIn",
        "common.Control.zoomOut",
    }
)
"""``run_action`` names copperlint may send. Each is a view or undo-stack action that opens no dialog;
an action that opens a modal never replies over IPC and leaves the dialog open."""

RULE_AREA_PREFIX: Final = "copperlint:"
_RULE_AREA_NAME_RE: Final = re.compile(r"^copperlint:[A-Za-z0-9_.:/+-]{1,96}$")
_USER_LAYER_RE: Final = re.compile(r"^(User\.[1-9][0-9]?|Dwgs\.User|Cmts\.User|Eco1\.User|Eco2\.User)$")
_COPPER_LAYER_RE: Final = re.compile(r"^(F\.Cu|B\.Cu|In[1-9][0-9]?\.Cu)$")


def is_overlay_layer_name(name: str) -> bool:
    """True for layers copperlint may draw overlays on: ``User.N``, ``Dwgs/Cmts/Eco1/Eco2.User``."""
    return bool(_USER_LAYER_RE.match(name))


def is_copper_layer_name(name: str) -> bool:
    return bool(_COPPER_LAYER_RE.match(name))


def is_rule_area_name(name: str) -> bool:
    return bool(_RULE_AREA_NAME_RE.match(name))


def normalize_rotation(mdeg: int) -> int:
    return mdeg % FULL_TURN_MDEG


# --------------------------------------------------------------------------- errors


class BridgeError(Exception):
    """Base class for bridge failures."""


class Refused(BridgeError):
    """A write was refused by the bridge's own rules. Nothing was sent to KiCad.

    ``reason`` is a stable code: ``locked``, ``held``, ``flip_unsupported``, ``unknown_footprint``,
    ``bad_transform``,
    ``overlay_layer_not_set``, ``layer_not_allowed``, ``layer_not_enabled``, ``rule_area_name``,
    ``rule_area_layer``, ``bad_shape``, ``not_created_by_copperlint``, ``item_mismatch``,
    ``action_not_allowed``, ``unsafe_path``, ``paused``.
    """

    def __init__(self, reason: str, detail: str, items: Sequence[str] = ()) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail
        self.items = tuple(items)


class KiCadBusy(BridgeError):
    """KiCad answered "busy" (usually a modal dialog is open). Raised by backends for one request;
    ``Bridge`` retries it and raises ``BusyTimeout`` once its retry budget is spent."""


class BusyTimeout(BridgeError):
    """KiCad stayed busy for the whole retry budget. Nothing from the failed step remains applied."""


class Disconnected(BridgeError):
    """No KiCad, no open board, or the socket failed. A write that failed this way may or may not have
    reached KiCad; re-read the board before retrying."""


class CommitFailed(BridgeError):
    """A step failed after KiCad had opened a commit and the commit could not be dropped either.

    The open commit's changes are not visible in KiCad until pushed; KiCad discards them when the client
    disconnects. The session must re-read the board."""


# --------------------------------------------------------------------------- value types


@dataclass(frozen=True, slots=True)
class FootprintPose:
    """Live pose of one footprint. ``uuid`` is KiCad's footprint KIID string."""

    uuid: str
    ref: str
    x: int
    y: int
    rot: int
    side: Side
    locked: bool


@dataclass(frozen=True, slots=True)
class FootprintTransform:
    """Target pose for one footprint. ``None`` fields keep the live value.

    ``lock=True`` locks the footprint after the move (allowed); ``lock=False`` on a locked footprint is an
    unlock and is always refused.
    """

    uuid: str
    x: int | None = None
    y: int | None = None
    rot: int | None = None
    side: Side | None = None
    lock: bool | None = None

    def target(self, live: FootprintPose) -> FootprintPose:
        return FootprintPose(
            uuid=live.uuid,
            ref=live.ref,
            x=live.x if self.x is None else int(self.x),
            y=live.y if self.y is None else int(self.y),
            rot=live.rot if self.rot is None else normalize_rotation(int(self.rot)),
            side=live.side if self.side is None else Side(self.side),
            locked=live.locked if self.lock is None else bool(self.lock),
        )


@dataclass(frozen=True, slots=True)
class CopperSignature:
    """Cheap board-wide change signal for what footprint boxes cannot see: tracks, vias, zones, the board
    outline and the net list. ``digest`` is an order-independent hash (KiCad returns items in a different
    order after an undo); ``counts`` is ``(("tracks", n), ("vias", n), ("zones", n), ("outline", n),
    ("nets", n))``, for logs and for telling the user what changed."""

    digest: str
    counts: tuple[tuple[str, int], ...] = ()


Point: TypeAlias = tuple[int, int]


@dataclass(frozen=True, slots=True)
class OverlaySegment:
    start: Point
    end: Point
    width: int = 100_000


@dataclass(frozen=True, slots=True)
class OverlayPolygon:
    """Closed polygon; ``points`` without the repeated first point."""

    points: tuple[Point, ...]
    width: int = 100_000
    filled: bool = False


@dataclass(frozen=True, slots=True)
class OverlayCircle:
    center: Point
    radius: int
    width: int = 100_000
    filled: bool = False


OverlayShape: TypeAlias = OverlaySegment | OverlayPolygon | OverlayCircle


@dataclass(frozen=True, slots=True)
class RuleAreaSpec:
    """A KiCad rule area (keepout). ``name`` must start with ``copperlint:``; ``layers`` are copper layer
    names; ``outline`` is a closed polygon without the repeated first point."""

    name: str
    layers: tuple[str, ...]
    outline: tuple[Point, ...]
    keepout_tracks: bool = False
    keepout_vias: bool = False
    keepout_pads: bool = False
    keepout_copper: bool = False
    keepout_footprints: bool = False


CreateSpec: TypeAlias = OverlayShape | RuleAreaSpec


@dataclass(frozen=True, slots=True)
class PlacedShape:
    """An overlay shape resolved onto a concrete layer (what a backend receives)."""

    shape: OverlayShape
    layer: str


@dataclass(frozen=True, slots=True)
class ItemInfo:
    """What a backend reports about an existing non-footprint item. ``kind`` is ``shape``,
    ``rule_area``, ``zone`` or ``other``."""

    uuid: str
    kind: str
    layers: tuple[str, ...] = ()
    name: str = ""


@dataclass(frozen=True, slots=True)
class CreatedItem:
    """One item copperlint created; recorded in the session log so it can be removed later."""

    uuid: str
    kind: str  # "overlay" or "rule_area"
    layers: tuple[str, ...]
    name: str = ""


@dataclass(frozen=True, slots=True)
class Step:
    """One unit of change = one KiCad commit = one undo entry."""

    transforms: tuple[FootprintTransform, ...] = ()
    create: tuple[CreateSpec, ...] = ()
    delete: tuple[str, ...] = ()
    message: str = "copperlint"

    def is_empty(self) -> bool:
        return not (self.transforms or self.create or self.delete)


@dataclass(frozen=True, slots=True)
class StepResult:
    """``committed`` is False when nothing differed from the live board (no commit was opened).

    ``moved`` lists footprints actually sent to KiCad, ``unchanged`` those skipped because the live pose
    already matched, ``before`` their live poses before the step (for compensation), ``created`` every
    item created, ``deleted`` the ids removed and ``missing`` ids asked for deletion that no longer
    existed."""

    committed: bool
    moved: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()
    before: tuple[FootprintPose, ...] = ()
    created: tuple[CreatedItem, ...] = ()
    deleted: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()


class ConnectionState(Enum):
    CONNECTED = "connected"
    BUSY = "busy"
    NO_BOARD = "no_board"
    DISCONNECTED = "disconnected"


@dataclass(frozen=True, slots=True)
class BusyEvent:
    """Sent to the bridge's listener: ``busy=True`` when a request first meets a busy KiCad, ``False``
    once a request succeeds again. ``waited`` is seconds spent waiting so far."""

    busy: bool
    operation: str
    attempt: int = 0
    waited: float = 0.0


BusyListener: TypeAlias = Callable[[BusyEvent], None]


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded exponential backoff for "KiCad is busy"."""

    initial_delay: float = 0.05
    factor: float = 2.0
    max_delay: float = 1.0
    max_total: float = 30.0

    def delays(self) -> list[float]:
        out: list[float] = []
        delay, total = self.initial_delay, 0.0
        while total + delay <= self.max_total + 1e-9:
            out.append(delay)
            total += delay
            delay = min(delay * self.factor, self.max_delay)
        return out


# --------------------------------------------------------------------------- protocols


class BridgePort(Protocol):
    """Guarded access to the open board. All writes go through ``apply_step``."""

    def connection_state(self) -> ConnectionState: ...

    def board_text(self) -> str:
        """The board as ``.kicad_pcb`` text (works while a modal dialog is open)."""
        ...

    def placements(self) -> tuple[FootprintPose, ...]:
        """Live pose and lock state of every footprint, sorted by uuid."""
        ...

    def copper_signature(self) -> CopperSignature:
        """Change signal for tracks, vias, zones, outline and nets (see ``CopperSignature``). Costs one
        item read per kind; much more than ``footprint_boxes`` on a routed board, so poll it slowly."""
        ...

    def enabled_layers(self) -> frozenset[str]: ...

    @property
    def overlay_layer(self) -> str | None: ...

    def set_overlay_layer(self, name: str) -> None:
        """Choose the overlay layer. Refused unless a user drawing layer enabled on the board."""
        ...

    def apply_step(self, step: Step, *, held: Collection[str] = ()) -> StepResult:
        """Validate the whole step, then apply it as one KiCad commit (or refuse it whole).

        ``held``: footprint uuids locked by intent, a macro or the session; treated like KiCad locks.
        """
        ...

    def created_items(self) -> tuple[CreatedItem, ...]: ...

    def adopt_created(self, items: Sequence[CreatedItem]) -> None:
        """Register items created earlier (read back from a session log) so they can be removed."""
        ...

    def select(self, uuids: Sequence[str]) -> None: ...

    def clear_selection(self) -> None: ...

    def selection(self) -> tuple[str, ...]: ...

    def schematic_open(self) -> bool | None:
        """Whether a schematic is open in the KiCad that holds the board; ``None``: it cannot be asked."""
        ...

    def run_action(self, name: str) -> bool:
        """Run an allowlisted KiCad action; False if KiCad did not know it."""
        ...

    def undo(self) -> bool: ...

    def redo(self) -> bool: ...

    def zoom_fit(self) -> bool: ...

    def save_copy(self, path: str) -> None:
        """``save_as`` with project into a separate folder (for DRC). Never the open board's folder."""
        ...

    def pause(self) -> None:
        """Stop sending writes until ``resume``; writes meanwhile raise ``Refused('paused')``."""
        ...

    def resume(self) -> None: ...


class Backend(Protocol):
    """Raw, unguarded operations. Raise ``KiCadBusy`` for a busy reply and ``Disconnected`` when there is
    no KiCad / board. Only ``Bridge`` may call these."""

    def ping(self) -> None: ...

    def has_board(self) -> bool: ...

    def board_text(self) -> str: ...

    def board_path(self) -> str:
        """Absolute path of the open ``.kicad_pcb`` (may be empty for an unsaved board)."""
        ...

    def footprints(self) -> list[FootprintPose]: ...

    def footprint_boxes(self, uuids: Sequence[str]) -> dict[str, tuple[int, int, int, int]]:
        """Cheap change signal: KiCad's bounding box ``(x, y, width, height)`` of each of these footprints
        that still exists (about 100 times cheaper than ``footprints`` on a real board)."""
        ...

    def copper_signature(self) -> CopperSignature:
        """Order-independent signature of tracks, vias, zones, the outline (shapes on Edge.Cuts) and nets."""
        ...

    def enabled_layers(self) -> list[str]: ...

    def items_info(self, uuids: Sequence[str]) -> dict[str, ItemInfo]:
        """Info for those ids that exist and are not footprints."""
        ...

    def begin_commit(self) -> object: ...

    def push_commit(self, handle: object, message: str) -> None: ...

    def drop_commit(self, handle: object) -> None: ...

    def set_footprints(self, targets: Sequence[FootprintPose]) -> None:
        """Inside an open commit: set pose / side / lock of exactly these footprints.

        Must re-read each footprint and raise ``Refused('locked')`` without writing anything if one is
        locked at that moment (the bridge only sends unlocked footprints, so this catches a race)."""
        ...

    def create_shapes(self, shapes: Sequence[PlacedShape]) -> list[str]:
        """Inside an open commit; returns one new id per shape, in order."""
        ...

    def create_rule_areas(self, areas: Sequence[RuleAreaSpec]) -> list[str]: ...

    def remove_items(self, uuids: Sequence[str]) -> None: ...

    def select(self, uuids: Sequence[str]) -> None: ...

    def clear_selection(self) -> None: ...

    def selection(self) -> list[str]: ...

    def schematic_open(self) -> bool | None: ...

    def run_action(self, name: str) -> bool: ...

    def save_as(self, path: str) -> None: ...
