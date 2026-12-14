"""``Bridge``: the one guarded implementation of ``BridgePort``, over any ``Backend``.

Every write rule lives here so the in-memory fake and real KiCad behave the same. A step is validated
completely (static checks, then against a fresh read of the live board) before a commit is opened; a
refusal sends nothing. Busy replies are retried with bounded backoff; a step that still fails drops its
commit so nothing partial stays in KiCad.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from typing import TypeVar

from copperlint.bridge.kicad_ipc.port import (
    ACTION_ALLOWLIST,
    Backend,
    BridgeError,
    BusyEvent,
    BusyListener,
    BusyTimeout,
    CommitFailed,
    ConnectionState,
    CopperSignature,
    CreatedItem,
    Disconnected,
    FootprintPose,
    FootprintTransform,
    ItemInfo,
    KiCadBusy,
    OverlayCircle,
    OverlayPolygon,
    OverlaySegment,
    OverlayShape,
    PlacedShape,
    Refused,
    RetryPolicy,
    RuleAreaSpec,
    Step,
    StepResult,
    is_copper_layer_name,
    is_overlay_layer_name,
    is_rule_area_name,
)

T = TypeVar("T")

_COORD_LIMIT = 2**31
_MAX_SHAPE_WIDTH = 10_000_000  # 10 mm


def _check_coord(v: int, what: str) -> None:
    if not isinstance(v, int) or isinstance(v, bool) or not -_COORD_LIMIT < v < _COORD_LIMIT:
        raise Refused("bad_shape" if "shape" in what else "bad_transform", f"{what}: {v!r} is not an int nm")


def _check_point(p: tuple[int, int], what: str) -> None:
    if len(p) != 2:
        raise Refused("bad_shape", f"{what}: point needs two coordinates")
    _check_coord(p[0], what)
    _check_coord(p[1], what)


def _check_width(w: int, what: str) -> None:
    if not isinstance(w, int) or isinstance(w, bool) or not 0 < w <= _MAX_SHAPE_WIDTH:
        raise Refused("bad_shape", f"{what}: width {w!r} must be 1..{_MAX_SHAPE_WIDTH} nm")


def _check_shape(shape: OverlayShape) -> None:
    if isinstance(shape, OverlaySegment):
        _check_point(shape.start, "shape start")
        _check_point(shape.end, "shape end")
        _check_width(shape.width, "segment")
    elif isinstance(shape, OverlayPolygon):
        if len(shape.points) < 3:
            raise Refused("bad_shape", "polygon needs at least 3 points")
        for p in shape.points:
            _check_point(p, "shape polygon")
        _check_width(shape.width, "polygon")
    elif isinstance(shape, OverlayCircle):  # pyright: ignore[reportUnnecessaryIsInstance]
        _check_point(shape.center, "shape center")
        if not isinstance(shape.radius, int) or not 0 < shape.radius < _COORD_LIMIT:
            raise Refused("bad_shape", f"circle radius {shape.radius!r}")
        _check_width(shape.width, "circle")
    else:
        raise Refused("bad_shape", f"unsupported overlay type {type(shape).__name__}")


def _check_rule_area(area: RuleAreaSpec) -> None:
    if not is_rule_area_name(area.name):
        raise Refused("rule_area_name", f"rule area name {area.name!r} must look like 'copperlint:<name>'")
    if not area.layers:
        raise Refused("rule_area_layer", f"{area.name}: no layers")
    for layer in area.layers:
        if not is_copper_layer_name(layer):
            raise Refused("rule_area_layer", f"{area.name}: {layer!r} is not a copper layer")
    if len(area.outline) < 3:
        raise Refused("bad_shape", f"{area.name}: outline needs at least 3 points")
    for p in area.outline:
        _check_point(p, "shape rule area")


def _check_transform(t: FootprintTransform) -> None:
    for name in ("x", "y"):
        v = getattr(t, name)
        if v is not None:
            _check_coord(v, f"{t.uuid} {name}")
    if t.rot is not None and (not isinstance(t.rot, int) or isinstance(t.rot, bool)):
        raise Refused("bad_transform", f"{t.uuid}: rot {t.rot!r} is not int millidegrees")
    if t.side is not None and int(t.side) not in (0, 1):
        raise Refused("bad_transform", f"{t.uuid}: side {t.side!r}")


class Bridge:
    """Guarded ``BridgePort`` over a ``Backend``. Not thread-safe for concurrent writes: one session
    drives one bridge; ``pause`` / ``resume`` may be called from another thread."""

    def __init__(
        self,
        backend: Backend,
        *,
        retry: RetryPolicy | None = None,
        on_busy: BusyListener | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._backend = backend
        self._retry_policy = retry or RetryPolicy()
        self._on_busy = on_busy
        self._sleep = sleep
        self._busy = False
        self._paused = threading.Event()
        self._overlay_layer: str | None = None
        self._created: dict[str, CreatedItem] = {}

    # ------------------------------------------------------------------ retry queue

    @property
    def retry_policy(self) -> RetryPolicy:
        return self._retry_policy

    @contextmanager
    def using_retry(self, policy: RetryPolicy) -> Iterator[None]:
        """Use ``policy`` for the calls made inside the block (same thread; the bridge is not
        thread-safe for writes anyway). E.g. no retries for a poll, a long wait for an agent write."""
        old = self._retry_policy
        self._retry_policy = policy
        try:
            yield
        finally:
            self._retry_policy = old

    def _notify(self, event: BusyEvent) -> None:
        if self._on_busy is not None:
            self._on_busy(event)

    def _call(self, operation: str, fn: Callable[[], T], *, modal_safe: bool = False) -> T:
        """Run ``fn`` with the busy retry queue. ``modal_safe`` reads (board text, selection) answer
        even with a modal open, so their success does not end the busy state."""
        delays = self._retry_policy.delays()
        attempt = 0
        waited = 0.0
        while True:
            try:
                result = fn()
            except KiCadBusy as exc:
                if not self._busy:
                    self._busy = True
                    self._notify(BusyEvent(True, operation, attempt, waited))
                if attempt >= len(delays):
                    raise BusyTimeout(f"KiCad stayed busy for {waited:.1f} s during {operation}") from exc
                self._sleep(delays[attempt])
                waited += delays[attempt]
                attempt += 1
                continue
            if self._busy and not modal_safe:
                self._busy = False
                self._notify(BusyEvent(False, operation, attempt, waited))
            return result

    # ------------------------------------------------------------------ reads

    def connection_state(self) -> ConnectionState:
        try:
            self._backend.ping()
            if not self._backend.has_board():
                return ConnectionState.NO_BOARD
        except KiCadBusy:
            return ConnectionState.BUSY
        except Disconnected:
            return ConnectionState.DISCONNECTED
        return ConnectionState.BUSY if self._busy else ConnectionState.CONNECTED

    def board_text(self) -> str:
        return self._call("board_text", self._backend.board_text, modal_safe=True)

    def placements(self) -> tuple[FootprintPose, ...]:
        return tuple(sorted(self._call("footprints", self._backend.footprints), key=lambda p: p.uuid))

    def footprint_boxes(self, uuids: Sequence[str]) -> dict[str, tuple[int, int, int, int]]:
        return dict(self._call("footprint_boxes", lambda: self._backend.footprint_boxes(list(uuids))))

    def copper_signature(self) -> CopperSignature:
        return self._call("copper_signature", self._backend.copper_signature)

    def enabled_layers(self) -> frozenset[str]:
        return frozenset(self._call("enabled_layers", self._backend.enabled_layers))

    @property
    def overlay_layer(self) -> str | None:
        return self._overlay_layer

    def set_overlay_layer(self, name: str) -> None:
        if not is_overlay_layer_name(name):
            raise Refused("layer_not_allowed", f"{name!r} is not a user drawing layer")
        if name not in self.enabled_layers():
            raise Refused("layer_not_enabled", f"{name} is not enabled on this board; enable it in KiCad")
        self._overlay_layer = name

    def created_items(self) -> tuple[CreatedItem, ...]:
        return tuple(self._created.values())

    def adopt_created(self, items: Sequence[CreatedItem]) -> None:
        for item in items:
            if item.kind == "overlay" and all(is_overlay_layer_name(n) for n in item.layers):
                self._created[item.uuid] = item
            elif item.kind == "rule_area" and is_rule_area_name(item.name):
                self._created[item.uuid] = item
            else:
                raise Refused("not_created_by_copperlint", f"{item.uuid}: not an overlay or copperlint area")

    # ------------------------------------------------------------------ the write path

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def apply_step(self, step: Step, *, held: Collection[str] = ()) -> StepResult:
        if self._paused.is_set():
            raise Refused("paused", "the bridge is paused")
        if step.is_empty():
            return StepResult(committed=False)

        # 1. static checks (no KiCad access)
        seen: set[str] = set()
        for t in step.transforms:
            if t.uuid in seen:
                raise Refused("bad_transform", f"{t.uuid} appears twice in one step", [t.uuid])
            seen.add(t.uuid)
            _check_transform(t)
        shapes: list[OverlayShape] = []
        areas: list[RuleAreaSpec] = []
        for spec in step.create:
            if isinstance(spec, RuleAreaSpec):
                _check_rule_area(spec)
                areas.append(spec)
            else:
                _check_shape(spec)
                shapes.append(spec)
        if shapes:
            if self._overlay_layer is None:
                raise Refused("overlay_layer_not_set", "choose an overlay layer first")
            if not is_overlay_layer_name(self._overlay_layer):  # defensive; set_overlay_layer checks too
                raise Refused("layer_not_allowed", self._overlay_layer)
        unknown = [i for i in step.delete if i not in self._created]
        if unknown:
            raise Refused(
                "not_created_by_copperlint", "only items copperlint created can be deleted", unknown
            )
        if len(set(step.delete)) != len(step.delete):
            raise Refused("bad_shape", "an id appears twice in delete")

        # 2. checks against the live board
        changed: list[FootprintPose] = []
        before: list[FootprintPose] = []
        unchanged: list[str] = []
        if step.transforms:
            live = {p.uuid: p for p in self._call("footprints", self._backend.footprints)}
            missing_fp = [t.uuid for t in step.transforms if t.uuid not in live]
            if missing_fp:
                raise Refused("unknown_footprint", "footprints not on the board", missing_fp)
            locked: list[str] = []
            held_hit: list[str] = []
            flips: list[str] = []
            held_set = frozenset(held)
            for t in step.transforms:
                cur = live[t.uuid]
                target = t.target(cur)
                if target == cur:
                    unchanged.append(t.uuid)
                    continue
                if cur.locked:
                    locked.append(t.uuid)
                elif t.uuid in held_set:
                    held_hit.append(t.uuid)
                elif target.side != cur.side:
                    flips.append(t.uuid)
                changed.append(target)
                before.append(cur)
            if locked:
                raise Refused("locked", "footprints locked in KiCad are never moved or unlocked", locked)
            if held_hit:
                raise Refused("held", "footprints locked by intent, a macro or the session", held_hit)
            if flips:
                # KiCad 10.0.8: a flip inside an open commit is applied at once and is not part of the
                # commit's undo entry, so it cannot be one undoable step. Refuse until KiCad fixes that.
                raise Refused("flip_unsupported", "side changes cannot be undone as one step yet", flips)

        if shapes or areas:
            enabled = self.enabled_layers()
            if shapes and self._overlay_layer not in enabled:
                raise Refused("layer_not_enabled", f"overlay layer {self._overlay_layer} is not enabled")
            off = sorted({layer for a in areas for layer in a.layers if layer not in enabled})
            if off:
                raise Refused("layer_not_enabled", f"rule area layers not enabled: {', '.join(off)}")

        to_delete: list[str] = []
        missing: list[str] = []
        if step.delete:
            info = self._call("items_info", lambda: self._backend.items_info(list(step.delete)))
            mismatched: list[str] = []
            for uuid in step.delete:
                found = info.get(uuid)
                if found is None:
                    missing.append(uuid)
                elif not self._matches(self._created[uuid], found):
                    mismatched.append(uuid)
                else:
                    to_delete.append(uuid)
            if mismatched:
                raise Refused(
                    "item_mismatch", "live item no longer matches what copperlint created", mismatched
                )

        if not (changed or shapes or areas or to_delete):
            for uuid in missing:
                self._created.pop(uuid, None)
            return StepResult(committed=False, unchanged=tuple(unchanged), missing=tuple(missing))

        # 3. one commit
        layer = self._overlay_layer or ""
        placed = [PlacedShape(s, layer) for s in shapes]
        handle = self._call("begin_commit", self._backend.begin_commit)
        try:
            if changed:
                self._call("set_footprints", lambda: self._backend.set_footprints(changed))
            shape_ids: list[str] = []
            area_ids: list[str] = []
            if placed:
                shape_ids = self._call("create_shapes", lambda: self._backend.create_shapes(placed))
            if areas:
                area_ids = self._call("create_rule_areas", lambda: self._backend.create_rule_areas(areas))
            if len(shape_ids) != len(placed) or len(area_ids) != len(areas):
                raise BridgeError(
                    f"KiCad created {len(shape_ids)}/{len(placed)} shapes, {len(area_ids)}/{len(areas)} areas"
                )
            if to_delete:
                self._call("remove_items", lambda: self._backend.remove_items(to_delete))
            self._call("push_commit", lambda: self._backend.push_commit(handle, step.message))
        except BaseException as exc:
            try:
                self._call("drop_commit", lambda: self._backend.drop_commit(handle))
            except BridgeError as drop_exc:
                raise CommitFailed(f"step failed ({exc}) and its commit could not be dropped") from drop_exc
            raise

        created = [CreatedItem(i, "overlay", (layer,)) for i in shape_ids]
        created += [
            CreatedItem(i, "rule_area", a.layers, a.name) for i, a in zip(area_ids, areas, strict=True)
        ]
        for item in created:
            self._created[item.uuid] = item
        for uuid in (*to_delete, *missing):
            self._created.pop(uuid, None)
        return StepResult(
            committed=True,
            moved=tuple(p.uuid for p in changed),
            unchanged=tuple(unchanged),
            before=tuple(before),
            created=tuple(created),
            deleted=tuple(to_delete),
            missing=tuple(missing),
        )

    @staticmethod
    def _matches(created: CreatedItem, live: ItemInfo) -> bool:
        if created.kind == "overlay":
            return live.kind == "shape" and tuple(live.layers) == created.layers
        if created.kind == "rule_area":
            return live.kind == "rule_area" and live.name == created.name and is_rule_area_name(live.name)
        return False

    def clear_overlays(self) -> StepResult:
        """Remove every item this bridge knows it created, as one commit."""
        return self.apply_step(Step(delete=tuple(self._created), message="copperlint: clear overlays"))

    # ------------------------------------------------------------------ selection, actions, files

    def select(self, uuids: Sequence[str]) -> None:
        ids = list(uuids)
        self._call("select", lambda: self._backend.select(ids))

    def clear_selection(self) -> None:
        self._call("clear_selection", self._backend.clear_selection)

    def selection(self) -> tuple[str, ...]:
        return tuple(self._call("selection", self._backend.selection, modal_safe=True))

    def schematic_open(self) -> bool | None:
        return self._call("schematic_open", self._backend.schematic_open, modal_safe=True)

    def run_action(self, name: str) -> bool:
        if name not in ACTION_ALLOWLIST:
            raise Refused("action_not_allowed", f"{name!r} is not on the action allowlist")
        if self._paused.is_set():
            raise Refused("paused", "the bridge is paused")
        return self._call(f"run_action {name}", lambda: self._backend.run_action(name))

    def undo(self) -> bool:
        return self.run_action("common.Interactive.undo")

    def redo(self) -> bool:
        return self.run_action("common.Interactive.redo")

    def zoom_fit(self) -> bool:
        return self.run_action("common.Control.zoomFitObjects")

    def zoom_selection(self) -> bool:
        """Zoom the view to the current selection (call after ``select``)."""
        return self.run_action("common.Control.zoomFitSelection")

    def board_path(self) -> str:
        """Absolute path of the open board file ("" for an unsaved board)."""
        return self._call("board_path", self._backend.board_path, modal_safe=True)

    def save_copy(self, path: str) -> None:
        if not path.endswith(".kicad_pcb") or not os.path.isabs(path):
            raise Refused("unsafe_path", f"{path!r}: need an absolute path ending in .kicad_pcb")
        board = self._call("board_path", self._backend.board_path)
        dest_dir = os.path.normcase(os.path.realpath(os.path.dirname(path)))
        if board:
            board_dir = os.path.normcase(os.path.realpath(os.path.dirname(board)))
            if dest_dir == board_dir:
                raise Refused(
                    "unsafe_path", "copies must go to a folder other than the board's project folder"
                )
        self._call("save_as", lambda: self._backend.save_as(path))
