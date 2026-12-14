"""``KipyBackend``: the raw ``Backend`` over KiCad's IPC API (kicad-python / kipy), and ``connect_kicad``.

Unguarded by design: ``Bridge`` validates every write first. This module only translates types and maps
errors: a busy or not-ready reply becomes ``KiCadBusy`` (retried by the bridge), a socket failure or a
missing board becomes ``Disconnected``, any other API error a ``BridgeError``.

Behaviour relied on (verified in the KiCad 10.0.8 box with kipy 0.9.3): changes inside an open commit
show only after push; one push = one undo entry; a modal dialog makes item calls fail with "busy" at
once; ``run_action`` gives undo / redo / zoom; creating on a layer that is not enabled is silently
ignored. ``flip_items`` called inside an open commit is applied at once and is NOT part of the commit's
undo entry (undo leaves the part flipped), so side changes are refused instead of sent.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from kipy import KiCad
from kipy.board import Board
from kipy.board_types import (
    BoardCircle,
    BoardPolygon,
    BoardSegment,
    BoardShape,
    FootprintInstance,
    Zone,
)
from kipy.errors import ApiError
from kipy.errors import ConnectionError as KipyConnectionError
from kipy.geometry import Angle, PolygonWithHoles, PolyLine, PolyLineNode, Vector2
from kipy.proto.board.board_types_pb2 import BoardLayer, ZoneType
from kipy.proto.common.commands import editor_commands_pb2
from kipy.proto.common.commands.editor_commands_pb2 import RunActionStatus
from kipy.proto.common.envelope_pb2 import ApiStatusCode
from kipy.proto.common.types import KIID, DocumentType
from kipy.util.board_layer import canonical_name, layer_from_canonical_name

from copperlint.bridge.kicad_ipc.bridge import Bridge
from copperlint.bridge.kicad_ipc.port import (
    FULL_TURN_MDEG,
    BridgeError,
    BusyListener,
    CopperSignature,
    Disconnected,
    FootprintPose,
    ItemInfo,
    KiCadBusy,
    OverlayCircle,
    OverlayPolygon,
    OverlaySegment,
    PlacedShape,
    Refused,
    RetryPolicy,
    RuleAreaSpec,
    Side,
)

T = TypeVar("T")

_BUSY_CODES = frozenset({ApiStatusCode.AS_BUSY, ApiStatusCode.AS_NOT_READY})


def _mdeg(degrees: float) -> int:
    return round(degrees * 1000) % FULL_TURN_MDEG


def _layer(name: str) -> BoardLayer.ValueType:
    layer = layer_from_canonical_name(name)
    if layer == BoardLayer.BL_UNKNOWN:
        raise BridgeError(f"unknown layer name {name!r}")
    return layer


def _kiid(uuid: str) -> KIID:
    k = KIID()
    k.value = uuid
    return k


def _polyline(points: Sequence[tuple[int, int]]) -> PolyLine:
    line = PolyLine()
    for x, y in points:
        line.append(PolyLineNode.from_xy(int(x), int(y)))
    line.closed = True
    return line


class KipyBackend:
    """Backend over a live KiCad. ``timeout_ms`` must cover the slowest expected call (``update_items``
    on ~1500 footprints took up to 17 s in the box); actions that open dialogs are never sent."""

    def __init__(
        self,
        socket_path: str | None = None,
        token: str | None = None,
        *,
        timeout_ms: int = 30_000,
        client_name: str = "copperlint",
    ) -> None:
        self._kicad = KiCad(
            socket_path=socket_path, kicad_token=token, client_name=client_name, timeout_ms=timeout_ms
        )
        self._board: Board | None = None

    # -------------------------------------------------------------- plumbing

    def _guard(self, fn: Callable[[], T]) -> T:
        try:
            return fn()
        except ApiError as exc:
            msg = str(exc)
            if exc.code in _BUSY_CODES or "busy" in msg.lower() or "not ready" in msg.lower():
                raise KiCadBusy(msg) from None
            raise BridgeError(msg) from None
        except KipyConnectionError as exc:
            self._board = None
            raise Disconnected(str(exc)) from None

    def _b(self) -> Board:
        if self._board is None:
            docs = self._guard(lambda: self._kicad.get_open_documents(DocumentType.DOCTYPE_PCB))
            if not docs:
                raise Disconnected("KiCad has no board open")
            self._board = self._guard(self._kicad.get_board)
        return self._board

    def _footprint_objs(self, uuids: Sequence[str]) -> list[FootprintInstance]:
        board = self._b()
        items = self._guard(lambda: board.get_items_by_id([_kiid(u) for u in uuids]))
        found = {i.id.value: i for i in items if isinstance(i, FootprintInstance)}
        absent = [u for u in uuids if u not in found]
        if absent:
            raise BridgeError(f"footprints not found: {absent}")
        return [found[u] for u in uuids]

    @staticmethod
    def _pose(fp: FootprintInstance) -> FootprintPose:
        return FootprintPose(
            uuid=fp.id.value,
            ref=fp.reference_field.text.value,
            x=int(fp.position.x),
            y=int(fp.position.y),
            rot=_mdeg(fp.orientation.degrees),
            side=Side.BOTTOM if fp.layer == BoardLayer.BL_B_Cu else Side.TOP,
            locked=fp.locked,
        )

    # -------------------------------------------------------------- reads

    def ping(self) -> None:
        self._guard(self._kicad.ping)

    def has_board(self) -> bool:
        docs = self._guard(lambda: self._kicad.get_open_documents(DocumentType.DOCTYPE_PCB))
        if not docs:
            self._board = None
        return bool(docs)

    def board_text(self) -> str:
        board = self._b()
        return self._guard(board.get_as_string)

    def board_path(self) -> str:
        board = self._b()
        project_dir = self._guard(lambda: board.get_project().path)
        name = board.name
        if not project_dir or not name:
            return ""
        return os.path.join(project_dir, name)

    def footprints(self) -> list[FootprintPose]:
        board = self._b()
        return [self._pose(fp) for fp in self._guard(board.get_footprints)]

    def footprint_boxes(self, uuids: Sequence[str]) -> dict[str, tuple[int, int, int, int]]:
        board = self._b()
        cmd = editor_commands_pb2.GetBoundingBox()
        cmd.header.document.CopyFrom(board._doc)  # pyright: ignore[reportPrivateUsage]
        cmd.mode = editor_commands_pb2.BoundingBoxMode.BBM_ITEM_ONLY
        cmd.items.extend([_kiid(u) for u in uuids])
        # not Board.get_item_bounding_box: it drops missing ids and loses which box belongs to which item
        send = self._kicad._client.send  # pyright: ignore[reportPrivateUsage]
        response = self._guard(lambda: send(cmd, editor_commands_pb2.GetBoundingBoxResponse))
        out: dict[str, tuple[int, int, int, int]] = {}
        for item, box in zip(response.items, response.boxes, strict=False):
            out[item.value] = (
                int(box.position.x_nm),
                int(box.position.y_nm),
                int(box.size.x_nm),
                int(box.size.y_nm),
            )
        return out

    def copper_signature(self) -> CopperSignature:
        """Tracks, vias, zones, the outline (shapes on Edge.Cuts) and nets, hashed from their serialised
        protobuf, sorted per item (KiCad returns another order after an undo). Four item reads and one net
        read; nothing is converted beyond what kipy does for any read. Zone fills are part of a zone."""
        board = self._b()

        def digest(items: Sequence[Any]) -> list[bytes]:
            return sorted(
                hashlib.blake2b(i.proto.SerializeToString(deterministic=True), digest_size=8).digest()
                for i in items
            )

        parts: list[tuple[str, list[bytes]]] = [
            ("tracks", digest(self._guard(board.get_tracks))),
            ("vias", digest(self._guard(board.get_vias))),
            ("zones", digest(self._guard(board.get_zones))),
            (
                "outline",
                digest([s for s in self._guard(board.get_shapes) if canonical_name(s.layer) == "Edge.Cuts"]),
            ),
            ("nets", digest(self._guard(board.get_nets))),
        ]
        h = hashlib.sha256()
        for kind, ds in parts:
            h.update(kind.encode())
            for d in ds:
                h.update(d)
        return CopperSignature(h.hexdigest()[:16], tuple((k, len(ds)) for k, ds in parts))

    def enabled_layers(self) -> list[str]:
        board = self._b()
        return [canonical_name(layer) for layer in self._guard(board.get_enabled_layers)]

    def items_info(self, uuids: Sequence[str]) -> dict[str, ItemInfo]:
        board = self._b()
        out: dict[str, ItemInfo] = {}
        for uuid in uuids:  # one by one: a missing id must not hide the others
            try:
                items = self._guard(lambda u=uuid: board.get_items_by_id([_kiid(u)]))
            except KiCadBusy:
                raise
            except BridgeError:
                continue
            for item in items:
                if isinstance(item, BoardShape):
                    out[uuid] = ItemInfo(uuid, "shape", (canonical_name(item.layer),))
                elif isinstance(item, Zone):
                    kind = "rule_area" if item.is_rule_area() else "zone"
                    out[uuid] = ItemInfo(uuid, kind, tuple(canonical_name(x) for x in item.layers), item.name)
                elif not isinstance(item, FootprintInstance):
                    out[uuid] = ItemInfo(uuid, "other")
        return out

    # -------------------------------------------------------------- writes (inside a commit)

    def begin_commit(self) -> object:
        board = self._b()
        return self._guard(board.begin_commit)

    def push_commit(self, handle: object, message: str) -> None:
        board = self._b()
        self._guard(lambda: board.push_commit(handle, message))  # type: ignore[arg-type]

    def drop_commit(self, handle: object) -> None:
        board = self._b()
        self._guard(lambda: board.drop_commit(handle))  # type: ignore[arg-type]

    def set_footprints(self, targets: Sequence[FootprintPose]) -> None:
        board = self._b()
        objs = self._footprint_objs([t.uuid for t in targets])
        racing = [fp.id.value for fp in objs if fp.locked]
        if racing:
            raise Refused("locked", "footprint became locked before the write", racing)
        flips = [
            fp.id.value
            for fp, t in zip(objs, targets, strict=True)
            if (Side.BOTTOM if fp.layer == BoardLayer.BL_B_Cu else Side.TOP) != t.side
        ]
        if flips:  # flip_items inside a commit escapes the undo entry (verified 10.0.8); never send it
            raise Refused("flip_unsupported", "side changes are not supported over IPC", flips)
        for fp, t in zip(objs, targets, strict=True):
            fp.position = Vector2.from_xy(t.x, t.y)
            fp.orientation = Angle.from_degrees(t.rot / 1000)
            fp.locked = t.locked
        self._guard(lambda: board.update_items(objs))

    def create_shapes(self, shapes: Sequence[PlacedShape]) -> list[str]:
        board = self._b()
        objs: list[Any] = []
        for placed in shapes:
            s = placed.shape
            obj: BoardSegment | BoardPolygon | BoardCircle
            if isinstance(s, OverlaySegment):
                obj = BoardSegment()
                obj.start = Vector2.from_xy(*s.start)
                obj.end = Vector2.from_xy(*s.end)
            elif isinstance(s, OverlayPolygon):
                obj = BoardPolygon()
                poly = PolygonWithHoles()
                poly.outline = _polyline(s.points)
                obj.polygons.append(poly)
                obj.attributes.fill.filled = s.filled
            elif isinstance(s, OverlayCircle):  # pyright: ignore[reportUnnecessaryIsInstance]
                obj = BoardCircle()
                obj.center = Vector2.from_xy(*s.center)
                obj.radius_point = Vector2.from_xy(s.center[0] + s.radius, s.center[1])
                obj.attributes.fill.filled = s.filled
            else:
                raise BridgeError(f"unsupported shape {type(s).__name__}")
            obj.layer = _layer(placed.layer)
            obj.attributes.stroke.width = s.width
            objs.append(obj)
        created = self._guard(lambda: board.create_items(objs))
        return [c.id.value for c in created]  # type: ignore[attr-defined]

    def create_rule_areas(self, areas: Sequence[RuleAreaSpec]) -> list[str]:
        board = self._b()
        objs: list[Zone] = []
        for a in areas:
            z = Zone()
            z.type = ZoneType.ZT_RULE_AREA
            z.layers = [_layer(n) for n in a.layers]
            z.name = a.name
            outline = PolygonWithHoles()
            outline.outline = _polyline(a.outline)
            z.outline = outline
            ra = z.rule_area_settings
            if ra is None:
                raise BridgeError("kipy returned no rule area settings")
            ra.keepout_tracks = a.keepout_tracks
            ra.keepout_vias = a.keepout_vias
            ra.keepout_pads = a.keepout_pads
            ra.keepout_copper = a.keepout_copper
            ra.keepout_footprints = a.keepout_footprints
            objs.append(z)
        created = self._guard(lambda: board.create_items(objs))
        return [c.id.value for c in created]  # type: ignore[attr-defined]

    def remove_items(self, uuids: Sequence[str]) -> None:
        board = self._b()
        self._guard(lambda: board.remove_items_by_id([_kiid(u) for u in uuids]))

    # -------------------------------------------------------------- selection, actions, files

    def select(self, uuids: Sequence[str]) -> None:
        board = self._b()
        items = self._guard(lambda: board.get_items_by_id([_kiid(u) for u in uuids])) if uuids else []
        self._guard(board.clear_selection)
        if items:
            self._guard(lambda: board.add_to_selection(items))  # type: ignore[arg-type]

    def clear_selection(self) -> None:
        board = self._b()
        self._guard(board.clear_selection)

    def selection(self) -> list[str]:
        board = self._b()
        return [i.id.value for i in self._guard(board.get_selection)]  # type: ignore[attr-defined]

    def schematic_open(self) -> bool | None:
        # The one schematic request copperlint makes. A standalone pcbnew has no handler for it, and
        # there KiCad does not cross-probe either.
        try:
            docs = self._guard(lambda: self._kicad.get_open_documents(DocumentType.DOCTYPE_SCHEMATIC))
        except (KiCadBusy, Disconnected):
            raise
        except BridgeError:
            return None
        return bool(docs)

    def run_action(self, name: str) -> bool:
        resp = self._guard(lambda: self._kicad.run_action(name))
        return resp.status == RunActionStatus.RAS_OK  # type: ignore[attr-defined]

    def save_as(self, path: str) -> None:
        board = self._b()
        self._guard(lambda: board.save_as(path, overwrite=True, include_project=True))


def connect_kicad(
    socket_path: str | None = None,
    token: str | None = None,
    *,
    timeout_ms: int = 30_000,
    retry: RetryPolicy | None = None,
    on_busy: BusyListener | None = None,
) -> Bridge:
    """A guarded ``Bridge`` to the KiCad at ``socket_path`` (default: ``KICAD_API_SOCKET`` or the
    platform default). Connection is lazy; check ``connection_state()``."""
    return Bridge(KipyBackend(socket_path, token, timeout_ms=timeout_ms), retry=retry, on_busy=on_busy)
