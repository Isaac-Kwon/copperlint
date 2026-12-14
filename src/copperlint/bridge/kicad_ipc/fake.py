"""In-memory ``Backend`` with KiCad's observed IPC semantics, for unit tests.

Mirrors what the KiCad 10 box showed: changes inside an open commit are invisible until pushed and
discarded by drop; one pushed commit is one undo entry; a modal dialog makes item reads and writes fail
with "busy" while the board text and selection still answer; shapes on a layer that is not enabled are
silently not created (the bridge checks first). Use ``fake_bridge()`` to get a guarded ``Bridge``.
"""

from __future__ import annotations

import copy
import hashlib
import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from copperlint.bridge.kicad_ipc.bridge import Bridge
from copperlint.bridge.kicad_ipc.port import (
    BusyListener,
    CopperSignature,
    Disconnected,
    FootprintPose,
    ItemInfo,
    KiCadBusy,
    PlacedShape,
    Refused,
    RetryPolicy,
    RuleAreaSpec,
    Side,
)

DEFAULT_LAYERS = ("F.Cu", "B.Cu", "F.SilkS", "B.SilkS", "Edge.Cuts", "Dwgs.User", "Cmts.User", "User.1")


@dataclass
class FakeItem:
    uuid: str
    kind: str  # "shape", "rule_area", "zone", "other"
    layers: tuple[str, ...]
    name: str = ""
    spec: object = None


@dataclass
class _State:
    footprints: dict[str, FootprintPose] = field(default_factory=lambda: {})
    items: dict[str, FakeItem] = field(default_factory=lambda: {})
    copper: dict[str, tuple[str, ...]] = field(default_factory=lambda: {})
    """Board copper the footprint model has no field for: kind (``tracks``, ``vias``, ``zones``, ``outline``,
    ``nets``) to opaque item strings. Part of the undo state, like KiCad's."""


class FakeBackend:
    """In-memory board. Public attributes are for test setup and assertions.

    * ``busy_calls``: the next N item requests raise ``KiCadBusy`` (simulates a short modal).
    * ``modal_open``: while True every item request raises ``KiCadBusy``.
    * ``busy_hook``: optional callable run on each busy refusal (e.g. to close the modal later).
    * ``connected`` / ``board_open``: simulate KiCad gone / no board.
    * ``commits``: messages of pushed commits; ``update_log``: footprint uuids sent per update call.
    """

    def __init__(
        self,
        footprints: Sequence[FootprintPose] = (),
        *,
        enabled_layers: Sequence[str] = DEFAULT_LAYERS,
        path: str = "/fake/project/board.kicad_pcb",
    ) -> None:
        self._state = _State({p.uuid: p for p in footprints}, {})
        self.enabled = list(enabled_layers)
        self.path = path
        self.connected = True
        self.board_open = True
        self.modal_open = False
        self.busy_calls = 0
        self.busy_hook: Callable[[str], None] | None = None
        self.busy_refusals = 0
        self.lock_on_write: set[str] = set()
        self._open: tuple[int, _State] | None = None
        self._ids = itertools.count(1)
        self._commit_ids = itertools.count(1)
        self.undo_stack: list[tuple[_State, str]] = []
        self.redo_stack: list[tuple[_State, str]] = []
        self.commits: list[str] = []
        self.update_log: list[tuple[str, ...]] = []
        self.selected: list[str] = []
        self.schematic: bool | None = None
        """What ``schematic_open`` answers."""
        self.saved_copies: list[str] = []
        self.actions: list[str] = []
        self.board_text_calls = 0
        self.footprint_reads = 0
        self.box_reads = 0
        self.copper_reads = 0

    # -------------------------------------------------------------- test helpers

    def add_footprint(self, pose: FootprintPose) -> None:
        self._state.footprints[pose.uuid] = pose

    def user_edit(self, uuid: str, **changes: object) -> None:
        """Simulate the user changing a footprint in the GUI (one undo entry)."""
        self._push_undo("user edit")
        self._state.footprints[uuid] = replace(self._state.footprints[uuid], **changes)  # type: ignore[arg-type]

    def user_edit_copper(self, kind: str, items: Sequence[str]) -> None:
        """Simulate the user adding / changing tracks, vias, zones, outline or nets (one undo entry)."""
        self._push_undo("user copper edit")
        self._state.copper[kind] = tuple(items)

    def add_foreign_item(self, kind: str, layers: tuple[str, ...], name: str = "") -> str:
        uuid = self._new_id()
        self._state.items[uuid] = FakeItem(uuid, kind, layers, name)
        return uuid

    def live_items(self) -> dict[str, FakeItem]:
        return dict(self._state.items)

    def pose(self, uuid: str) -> FootprintPose:
        return self._state.footprints[uuid]

    @property
    def commit_open(self) -> bool:
        return self._open is not None

    # -------------------------------------------------------------- internals

    def _new_id(self) -> str:
        return f"00000000-0000-4000-8000-{next(self._ids):012d}"

    def _check_connected(self) -> None:
        if not self.connected:
            raise Disconnected("KiCad is not running")
        if not self.board_open:
            raise Disconnected("no board is open")

    def _item_request(self, op: str) -> None:
        self._check_connected()
        if self.modal_open or self.busy_calls > 0:
            if self.busy_calls > 0:
                self.busy_calls -= 1
            self.busy_refusals += 1
            if self.busy_hook is not None:
                self.busy_hook(op)
            raise KiCadBusy(f"KiCad is busy and cannot respond to API requests right now ({op})")

    def _work(self) -> _State:
        return self._open[1] if self._open is not None else self._state

    def _push_undo(self, message: str) -> None:
        self.undo_stack.append((copy.deepcopy(self._state), message))
        self.redo_stack.clear()

    # -------------------------------------------------------------- Backend

    def ping(self) -> None:
        if not self.connected:
            raise Disconnected("KiCad is not running")

    def has_board(self) -> bool:
        self.ping()
        return self.board_open

    def board_text(self) -> str:
        self._check_connected()  # answers while a modal is open, like KiCad
        self.board_text_calls += 1
        lines = [
            f'  (footprint "{p.ref}" (uuid "{p.uuid}") (at {p.x} {p.y} {p.rot}))'
            for p in self._state.footprints.values()
        ]
        return "(kicad_pcb\n" + "\n".join(lines) + "\n)\n"

    def board_path(self) -> str:
        self._check_connected()
        return self.path

    def footprints(self) -> list[FootprintPose]:
        self._item_request("get_footprints")
        self.footprint_reads += 1
        return list(self._state.footprints.values())

    def footprint_boxes(self, uuids: Sequence[str]) -> dict[str, tuple[int, int, int, int]]:
        """Stand-in for KiCad's bounding boxes. Like the real ones it is blind to a 180 degree turn: the
        box holds the position and the orientation modulo 180 degrees (in the width / height slots)."""
        self._item_request("get_item_bounding_box")
        self.box_reads += 1
        return {
            u: (p.x, p.y, p.rot % 180_000, int(p.side))
            for u in uuids
            if (p := self._state.footprints.get(u)) is not None
        }

    def copper_signature(self) -> CopperSignature:
        """Order-independent, like the real one. Counts the kinds in ``copper`` that exist."""
        self._item_request("get_items")
        self.copper_reads += 1
        kinds = ("tracks", "vias", "zones", "outline", "nets")
        counts = tuple((k, len(self._state.copper.get(k, ()))) for k in kinds)
        h = hashlib.sha256()
        for k in kinds:
            for item in sorted(self._state.copper.get(k, ())):
                h.update(f"{k}|{item}|".encode())
        return CopperSignature(h.hexdigest()[:16], counts)

    def enabled_layers(self) -> list[str]:
        self._item_request("get_enabled_layers")
        return list(self.enabled)

    def items_info(self, uuids: Sequence[str]) -> dict[str, ItemInfo]:
        self._item_request("get_items_by_id")
        out: dict[str, ItemInfo] = {}
        for uuid in uuids:
            item = self._state.items.get(uuid)
            if item is not None:
                out[uuid] = ItemInfo(uuid, item.kind, item.layers, item.name)
        return out

    def begin_commit(self) -> object:
        self._item_request("begin_commit")
        if self._open is not None:
            raise RuntimeError("fake: a commit is already open")
        cid = next(self._commit_ids)
        self._open = (cid, copy.deepcopy(self._state))
        return cid

    def push_commit(self, handle: object, message: str) -> None:
        self._item_request("push_commit")
        if self._open is None or self._open[0] != handle:
            raise RuntimeError("fake: push of a commit that is not open")
        self._push_undo(message)
        self._state = self._open[1]
        self._open = None
        self.commits.append(message)

    def drop_commit(self, handle: object) -> None:
        self._check_connected()
        if self._open is None or self._open[0] != handle:
            raise RuntimeError("fake: drop of a commit that is not open")
        self._open = None

    def set_footprints(self, targets: Sequence[FootprintPose]) -> None:
        self._item_request("update_items")
        if self._open is None:
            raise RuntimeError("fake: update outside a commit")
        work = self._open[1]
        for uuid in self.lock_on_write:  # simulates the user locking between read and write
            if uuid in work.footprints:
                work.footprints[uuid] = replace(work.footprints[uuid], locked=True)
        racing = [t.uuid for t in targets if work.footprints[t.uuid].locked]
        if racing:
            raise Refused("locked", "footprint became locked before the write", racing)
        for t in targets:
            work.footprints[t.uuid] = replace(t, ref=work.footprints[t.uuid].ref)
        self.update_log.append(tuple(t.uuid for t in targets))

    def create_shapes(self, shapes: Sequence[PlacedShape]) -> list[str]:
        self._item_request("create_items")
        work = self._work()
        ids: list[str] = []
        for s in shapes:
            if s.layer not in self.enabled:  # KiCad ignores these silently
                continue
            uuid = self._new_id()
            work.items[uuid] = FakeItem(uuid, "shape", (s.layer,), spec=s.shape)
            ids.append(uuid)
        return ids

    def create_rule_areas(self, areas: Sequence[RuleAreaSpec]) -> list[str]:
        self._item_request("create_items")
        work = self._work()
        ids: list[str] = []
        for a in areas:
            uuid = self._new_id()
            work.items[uuid] = FakeItem(uuid, "rule_area", tuple(a.layers), a.name, spec=a)
            ids.append(uuid)
        return ids

    def remove_items(self, uuids: Sequence[str]) -> None:
        self._item_request("remove_items")
        work = self._work()
        absent = [u for u in uuids if u not in work.items]
        if absent:
            raise RuntimeError(f"fake: no valid items {absent}")
        for u in uuids:
            del work.items[u]

    def select(self, uuids: Sequence[str]) -> None:
        self._item_request("add_to_selection")
        self.selected = [u for u in uuids if u in self._state.footprints or u in self._state.items]

    def clear_selection(self) -> None:
        self._check_connected()
        self.selected = []

    def selection(self) -> list[str]:
        self._check_connected()  # answers while a modal is open
        return list(self.selected)

    def schematic_open(self) -> bool | None:
        self._check_connected()
        return self.schematic

    def run_action(self, name: str) -> bool:
        self._check_connected()
        self.actions.append(name)
        if name == "common.Interactive.undo":
            if self.undo_stack:
                prev, msg = self.undo_stack.pop()
                self.redo_stack.append((copy.deepcopy(self._state), msg))
                self._state = prev
            return True
        if name == "common.Interactive.redo":
            if self.redo_stack:
                nxt, msg = self.redo_stack.pop()
                self.undo_stack.append((copy.deepcopy(self._state), msg))
                self._state = nxt
            return True
        return name.startswith("common.Control.zoom") or name == "common.Control.centerSelection"

    def save_as(self, path: str) -> None:
        self._item_request("save_as")
        self.saved_copies.append(path)


def pose(
    uuid: str, x: int = 0, y: int = 0, rot: int = 0, side: Side = Side.TOP, locked: bool = False
) -> FootprintPose:
    """Convenience constructor; ``ref`` is derived from the uuid's last digits."""
    return FootprintPose(uuid=uuid, ref=f"U{uuid[-3:]}", x=x, y=y, rot=rot, side=side, locked=locked)


def fake_bridge(
    footprints: Sequence[FootprintPose] = (),
    *,
    enabled_layers: Sequence[str] = DEFAULT_LAYERS,
    retry: RetryPolicy | None = None,
    on_busy: BusyListener | None = None,
    sleep: Callable[[float], None] | None = None,
) -> tuple[Bridge, FakeBackend]:
    """A ``Bridge`` over a fresh ``FakeBackend``; ``sleep`` defaults to a no-op so retries are instant."""
    backend = FakeBackend(footprints, enabled_layers=enabled_layers)
    bridge = Bridge(
        backend,
        retry=retry or RetryPolicy(initial_delay=0.01, max_delay=0.1, max_total=1.0),
        on_busy=on_busy,
        sleep=sleep or (lambda _s: None),
    )
    return bridge, backend
