"""The service layer behind the HTTP API and the MCP tools.

``BoardSessionService`` is the contract a board session implements (the real one lives in ``board.py``, a
stub for tests in ``stub.py``). ``Daemon`` owns the registry of board sessions, the event bus, shutdown
and idle accounting. Everything returned to callers is plain JSON data (dicts, lists, strings, numbers).
Every method raises ``ServiceError`` for expected failures.

``actor`` is one of ``human:ui``, ``human:plugin``, ``cli``, ``agent:<mcp-session-id>``.
A result dict with ``"queued": True`` and ``"command": n`` means the command was queued behind a busy
KiCad; the HTTP layer answers 202 for it.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from copperlint import __version__
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.events import EventBus
from copperlint.daemon.runtime import Config, Paths

__all__ = [
    "BoardSessionService",
    "PlannerInputs",
    "Daemon",
    "ServiceError",
    "SessionContext",
    "SessionFactory",
    "SessionSpec",
]

JsonDict = dict[str, Any]


@dataclass(frozen=True)
class SessionSpec:
    """What ``POST /api/v1/sessions`` asks for. Paths are already validated (absolute, resolved)."""

    mode: str
    """``live``, ``offline`` or ``report``."""
    kicad_socket: str | None = None
    kicad_token: str | None = field(default=None, repr=False)
    board_path: Path | None = None
    intent_path: Path | None = None
    fab: str | None = None
    report_path: Path | None = None
    project_exclusions: bool | None = None
    """Apply the KiCad project's DRC exclusions to the lint; ``None`` follows the daemon config."""

    def key(self) -> tuple[str, str]:
        """Identity for de-duplication: the same key returns the existing session."""
        if self.mode == "live":
            from copperlint.daemon.kicad_discovery import default_socket, normalise_socket

            # no socket means kicad-python's default endpoint: the same KiCad as the plugin's session
            return ("live", normalise_socket(self.kicad_socket) if self.kicad_socket else default_socket())
        if self.mode == "offline":
            return ("offline", os.path.normcase(str(self.board_path)))
        return ("report", os.path.normcase(str(self.report_path)))


@dataclass(frozen=True)
class PlannerInputs:
    """What the planner tools read from a board session: the board as the session holds it, the intent
    document it loaded, where the intent file lives (or would be created), the facts and the lint body."""

    static: Any
    """``BoardStatic``."""
    board_text: str
    board_path: Path | None
    intent_doc: Mapping[str, Any]
    intent_path: Path | None
    """The session's intent file, or the default ``<board dir>/copperlint/design_intent.yaml`` when it has
    none yet; ``None`` when the session has no project folder."""
    facts: Mapping[str, Any]
    report_body: Mapping[str, Any]
    state_hash: str
    outline_box: tuple[int, int, int, int] | None = None
    """The board outline's box, board-local nm; ``None`` without an outline."""


@dataclass
class SessionContext:
    """What the daemon hands to a board session at creation."""

    sid: str
    bus: EventBus
    paths: Paths
    config: Config
    clock: Callable[[], float] = time.monotonic

    def emit(self, type: str, **data: Any) -> int:  # noqa: A002
        """Publish an event for this session on the bus (SSE ``event:`` types of the spec)."""
        return self.bus.publish(type, data, session=self.sid)


@runtime_checkable
class BoardSessionService(Protocol):
    """One open board. Thread safe: mutating calls marshal to the session's worker thread."""

    sid: str

    # -- reads (served from the latest snapshot, never wait for KiCad)
    def info(self) -> JsonDict:
        """SessionInfo: session, mode, board, connection, agents, state_hash, placement_hash, score, txn,
        checkpoints, overlays (layer, layers = enabled overlay layers, count, stale), drc, base_file_changed,
        queued_commands."""
        ...

    def report(self, *, drc: bool = False, state_hash: str | None = None) -> Mapping[str, Any]:
        """The full report (envelope + body with every violation)."""
        ...

    def components(self) -> list[JsonDict]: ...
    def facts(self) -> Mapping[str, Any]: ...
    def board_svg(
        self, side: str, focus: str | None, width: int, omit: str | None = None, actor: str = "human:ui"
    ) -> str:
        """SVG text; unknown ``focus`` raises ``unknown_violation``."""
        ...

    def board_meta(self, side: str, shapes: str | None = None) -> JsonDict: ...
    def history(self) -> list[JsonDict]: ...
    def log(self, after_seq: int, limit: int) -> list[JsonDict]: ...
    def job(self, job: str) -> JsonDict: ...
    def selection(self) -> list[str]: ...
    def kicad_selection(self) -> JsonDict:
        """``{ids, at, schematic_open}``: the parts selected in KiCad now (live sessions)."""
        ...

    # -- actions (spec section 7; resolved moves in KiCad board coordinates)
    def preview(
        self,
        actions: Sequence[Mapping[str, Any]],
        expected_state_hash: str | None,
        auto_legalise: bool,
        actor: str | None = None,
    ) -> JsonDict: ...
    def apply(
        self,
        actions: Sequence[Mapping[str, Any]],
        message: str | None,
        expected_state_hash: str | None,
        auto_legalise: bool,
        actor: str,
        allow_hard_increase: bool = False,
        note: str | None = None,
    ) -> JsonDict: ...

    # -- transactions
    def begin(self, label: str | None, actor: str) -> JsonDict: ...
    def commit(self, actor: str, note: str | None = None) -> JsonDict: ...
    def rollback(self, actor: str) -> JsonDict: ...
    def revert_to(self, checkpoint: int, actor: str) -> JsonDict: ...

    # -- agent governance
    def approve_commits(self, on: bool) -> JsonDict:
        """Human only: hold agent commits until the person accepts them."""
        ...

    def accept_txn(self, txn: int) -> JsonDict:
        """Human only: accept the waiting commit (the HARD gate runs now)."""
        ...

    def reject_txn(self, txn: int, reason: str) -> JsonDict:
        """Human only: roll the waiting commit back."""
        ...

    def limit_hit(self, actor: str, which: str, value: int) -> None:
        """Log and show that an agent limit counted outside the session was reached."""
        ...

    # -- overlays, selection, lint, jobs
    def render_overlays(self, spec: Mapping[str, Any], actor: str) -> JsonDict: ...
    def clear_overlays(self, actor: str) -> JsonDict: ...
    def set_overlay_auto(self, on: bool) -> JsonDict: ...
    def set_overlay_layer(self, layer: str) -> JsonDict:
        """Human only."""
        ...

    def select(
        self,
        ids: Sequence[str],
        refs: Sequence[str],
        violation_id: str | None,
        zoom: bool,
        cluster: str | None = None,
        sheet: str | None = None,
    ) -> JsonDict: ...
    def lock(self, ids: Sequence[str], actor: str) -> JsonDict: ...
    def lint_now(self) -> JsonDict: ...
    def run_drc(self) -> str:
        """Start a DRC job, return its id (``job-<n>``)."""
        ...

    def export_copy(self, dest: Path | None) -> JsonDict:
        """Offline only. ``dest`` was validated by the HTTP layer (``validate_export_dest``)."""
        ...

    def reload(self, discard: bool) -> JsonDict: ...

    # -- flow (schematic to placed board)
    def flow(self) -> JsonDict:
        """``copperlint/flow@0`` for this board, plus ``running`` (placer and DRC job ids or null)."""
        ...

    def skip_stage(self, stage: str, by: str | None, note: str, skip: bool) -> JsonDict:
        """Human only: skip a flow stage or take the skip back; returns the new flow."""
        ...

    def run_placer(
        self,
        mode: str | None,
        seed: int,
        actor: str,
        time_cap_s: float | None = None,
        scope: Mapping[str, Any] | None = None,
        slack: str = "plan",
        patterns: str = "rigid",
        note: str | None = None,
        preview: bool = False,
    ) -> str:
        """Start a placer job (``job-<n>``); its result is applied as one undoable step. ``mode`` None picks
        scratch or improve from the board state; ``time_cap_s`` caps the wall time (the incumbent applies)."""
        ...

    def cancel_job(self, job: str, actor: str = "human") -> JsonDict:
        """Stop a running placer job: it ends ``cancelled`` with nothing applied. Returns the job view."""
        ...

    # -- staged assembly (plan file under copperlint/, steps through the HARD gate)
    def get_assembly(
        self,
        kind: str,
        cluster: str | None,
        cursor: str | None,
        actor: str = "cli",
        *,
        compact: bool = False,
        ids: bool = False,
    ) -> JsonDict: ...
    def assembly_step(
        self,
        args: Mapping[str, Any],
        actor: str,
        source: str | None = None,
        on_step: Callable[[], None] | None = None,
        should_yield: Callable[[], bool] | None = None,
    ) -> JsonDict: ...
    def propose_assembly(
        self, args: Mapping[str, Any], actor: str, should_yield: Callable[[], bool] | None = None
    ) -> JsonDict: ...
    def placement_map(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """The colour map of one part (read only); keys: ref | id, rot_mdeg, pitch_nm, radius_nm, centre_nm,
        exact_cells, predict_cells, max_cells, cluster + actions (a hand draft), expected_state_hash. A window
        request for more than the default cell count answers {job, status}: poll ``job`` for the map."""
        ...

    def variants_run(self, args: Mapping[str, Any], actor: str) -> JsonDict: ...
    def variants_route(self, args: Mapping[str, Any], actor: str) -> JsonDict: ...
    def variants_route_doc(self, scope: str, vid: str) -> JsonDict: ...
    def variants_svg(self, scope: str, vid: str, opts: Mapping[str, Any]) -> str: ...
    def variants_preview(self, args: Mapping[str, Any], actor: str) -> JsonDict: ...
    def variants_pick(self, args: Mapping[str, Any], actor: str, login: str | None = None) -> JsonDict: ...
    def set_assembly_review(self, state: str, by: str, actor: str) -> JsonDict: ...
    def assembly_shapes(self, focus: str | None = None) -> JsonDict: ...
    def render_assembly_overlays(self, parts: Sequence[str], focus: str | None, actor: str) -> JsonDict: ...
    def clear_assembly_overlays(self, actor: str) -> JsonDict: ...

    # -- planner tools (intent proposals; never the board)
    def planner_inputs(self) -> PlannerInputs: ...
    def assembly_plan_doc(self) -> JsonDict | None:
        """The stored assembly plan document, or ``None`` when there is none (read only)."""
        ...

    def assembly_held_rows(self) -> frozenset[int]:
        """Rows ``propose_assembly`` passes to the author as held: locked, intent-locked or anchored parts
        and the session's held parts on the board."""
        ...

    def write_intent(self, write: Callable[[], JsonDict]) -> JsonDict:
        """Run a person's ``write`` of the intent file on the session, so that no transaction can begin
        meanwhile; raises ``transaction_open``, before ``write`` runs, while one is open."""
        ...

    def refuse_open_transaction(self) -> None:
        """Raise ``transaction_open`` while a transaction is open or waits for a person."""
        ...

    def intent_written(self, path: Path) -> None:
        """The intent file ``path`` was written by the planner tools: adopt it as the session's intent
        file when it had none, read it again and re-lint."""
        ...

    def note_person(self, event: str, **fields: Any) -> None:
        """One line in the session log for a person's action made outside the session."""
        ...

    # -- human-only operations
    def apply_place_preview(self, job: str, expected_state_hash: str, actor: str) -> JsonDict: ...
    def discard_preview(self, key: str) -> JsonDict: ...
    def assembly_step_apply(
        self, preview_id: str, expected_state_hash: str, actor: str, source: str | None, login: str | None
    ) -> JsonDict: ...
    def hand_preview(
        self, cid: str, actions: Sequence[Mapping[str, Any]], expected_state_hash: str | None, actor: str
    ) -> JsonDict: ...
    def hand_apply(
        self, cid: str, actions: Sequence[Mapping[str, Any]], expected_state_hash: str | None, actor: str,
        login: str | None = None,
    ) -> JsonDict: ...  # fmt: skip
    def hand_done(self, args: Mapping[str, Any], actor: str) -> JsonDict: ...
    def hand_state(self, args: Mapping[str, Any], actor: str) -> JsonDict: ...
    def hand_suggest(
        self, cid: str, mode: str, seed: int, may_move_mine: bool, expected_state_hash: str | None, actor: str
    ) -> str: ...
    def current_hash(self) -> str: ...
    def part_pose(self, token: str, other: str | None = None) -> JsonDict: ...
    def hard_under_intent(self, doc: Mapping[str, Any]) -> JsonDict: ...
    def pause_agents(self) -> JsonDict: ...
    def resume_agents(self) -> JsonDict: ...
    def held_parts(self) -> JsonDict:
        """The parts held now (``{id, ref}`` rows) and the count of a pending bulk change's parts."""
        ...

    def release_hold(self, ids: Sequence[str]) -> JsonDict:
        """Session holds only; never a KiCad unlock."""
        ...

    def clear_board(self, release: Sequence[str], actor: str) -> JsonDict:
        """Move every part that may move into a grid beside the outline, as one transaction that keeps the
        HARD rise. A person's action in the window only."""
        ...

    def decide_bulk_change(self, decision: str) -> JsonDict:
        """Settle the pending bulk change (``hold`` | ``leave``). Person only; no MCP tool calls this."""
        ...

    def release_all_holds(self) -> JsonDict:
        """Release every session hold. Person only; no MCP tool calls this."""
        ...

    def decide_checkpoint(self, job: str, decision: str, note: str | None) -> JsonDict: ...
    def request_checkpoint(self, kind: str, message: str, actor: str) -> str: ...
    def cancel_command(self, n: int) -> JsonDict: ...
    def set_ui_visible(self, visible: bool, window: str | None = None) -> None: ...

    # -- lifecycle
    def is_idle(self) -> bool:
        """True when no transaction is open and no job is running (idle-exit check)."""
        ...

    def close(self) -> None:
        """Stop the watcher, wait for the current command, cancel queued ones, commit an open transaction
        with the HARD gate (roll back when HARD rose), log it."""
        ...


SessionFactory = Callable[[SessionSpec, SessionContext], BoardSessionService]


def _default_factory() -> SessionFactory:
    """The real board session when ``copperlint.daemon.board`` provides ``create_session``, else the stub."""
    if importlib.util.find_spec("copperlint.daemon.board") is not None:
        mod = importlib.import_module("copperlint.daemon.board")
        factory = getattr(mod, "create_session", None)
        if callable(factory):
            return factory  # type: ignore[no-any-return]  # pyright: ignore[reportReturnType]
    from copperlint.daemon.stub import create_stub_session

    return create_stub_session


class McpSessionRegistry:
    """Accounting of MCP sessions for ``GET /api/v1/mcp-sessions``; the MCP layer fills it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, JsonDict] = {}

    def update(self, mcp_session_id: str, info: JsonDict) -> None:
        with self._lock:
            self._items[mcp_session_id] = info

    def remove(self, mcp_session_id: str) -> None:
        with self._lock:
            self._items.pop(mcp_session_id, None)

    def snapshot(self) -> list[JsonDict]:
        with self._lock:
            return [dict(v, mcp_session=k) for k, v in sorted(self._items.items())]


class Daemon:
    """Registry of board sessions plus daemon-wide state. One per daemon process."""

    def __init__(
        self,
        paths: Paths,
        config: Config,
        *,
        instance_id: str,
        session_factory: SessionFactory | None = None,
        bus: EventBus | None = None,
        clock: Callable[[], float] = time.monotonic,
        version: str = __version__,
        host: str = "cli",
        started_at: str | None = None,
    ) -> None:
        self.paths = paths
        self.config = config
        self.instance_id = instance_id
        self.version = version
        self.host = host
        """How this daemon was started (``plugin``, ``app`` or ``cli``)."""
        self.exe = sys.executable
        self.started_at = started_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.before_exit: list[Callable[[], None]] = []
        """Run by the shutdown sequence after the sessions are closed, just before the server stops."""
        self.bus = bus or EventBus()
        self.clock = clock
        self.mcp_sessions = McpSessionRegistry()
        self._factory = session_factory
        self._lock = threading.RLock()
        self._sessions: dict[str, BoardSessionService] = {}
        self._keys: dict[tuple[str, str], str] = {}
        self._next = 1
        self._last_activity = clock()
        self.shutting_down = False
        self.on_shutdown: Callable[[], None] | None = None
        """Set by the server: stops the serve loop. Called once from ``request_shutdown``."""
        self._shutdown_started = False

    # ---- sessions
    @property
    def factory(self) -> SessionFactory:
        if self._factory is None:
            self._factory = _default_factory()
        return self._factory

    def existing_session(self, spec: SessionSpec) -> str | None:
        """Id of the open session for the same board or socket, if any. A live spec without a socket (an
        agent's ``open_session``) that matches nothing by key still finds the one live session, when
        there is exactly one: the KiCad the user already attached from the plugin."""
        with self._lock:
            sid = self._keys.get(spec.key())
            if sid is not None and sid in self._sessions:
                return sid
            if spec.mode == "live" and not spec.kicad_socket:
                live = sorted({v for k, v in self._keys.items() if k[0] == "live" and v in self._sessions})
                if len(live) == 1:
                    return live[0]
            return None

    def open_session(self, spec: SessionSpec, *, fresh: bool = False) -> JsonDict:
        """A new board session, or the existing one for the same key. With ``fresh`` an existing one is
        closed first (an open transaction is committed through the HARD gate) and the board is read again."""
        if fresh:
            old = self.existing_session(spec)
            if old is not None:
                self.close_session(old)
        with self._lock:
            known = self.existing_session(spec)
            if known is not None:
                return self._sessions[known].info()
            sid = f"s{self._next}"
            self._next += 1
            ctx = SessionContext(sid, self.bus, self.paths, self.config, self.clock)
            session = self.factory(spec, ctx)
            self._sessions[sid] = session
            self._keys[spec.key()] = sid
            self.bus.publish("sessions", {"sessions": sorted(self._sessions), "opened": sid})
            return session.info()

    def get_session(self, sid: str) -> BoardSessionService:
        with self._lock:
            s = self._sessions.get(sid)
        if s is None:
            raise ServiceError("unknown_session", f"no session {sid!r}")
        return s

    def resolve_session(self, sid: str | None) -> BoardSessionService:
        """For tools with an optional ``session`` argument."""
        if sid is not None:
            return self.get_session(sid)
        with self._lock:
            if not self._sessions:
                raise ServiceError("no_session", "no board session is open")
            if len(self._sessions) > 1:
                raise ServiceError(
                    "session_required",
                    "several sessions are open",
                    details={"sessions": sorted(self._sessions)},
                )
            return next(iter(self._sessions.values()))

    def close_session(self, sid: str) -> None:
        s = self.get_session(sid)
        s.close()
        with self._lock:
            self._sessions.pop(sid, None)
            for k, v in list(self._keys.items()):
                if v == sid:
                    del self._keys[k]
        self.bus.publish("sessions", {"sessions": sorted(self._sessions), "closed": sid})

    def session_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._sessions, key=lambda s: int(s[1:]))

    def session_infos(self) -> list[JsonDict]:
        with self._lock:
            items = [self._sessions[s] for s in sorted(self._sessions, key=lambda s: int(s[1:]))]
        return [s.info() for s in items]

    def kicad_instances(self) -> JsonDict:
        """Running KiCad instances that answer on their IPC endpoint (``kicad_discovery``); none when
        kicad-python is not installed."""
        from copperlint.daemon.kicad_discovery import discover

        return {"instances": discover(), "probing": False}

    def live_session_for(self, socket: str) -> str | None:
        """The live session attached to the KiCad at ``socket``, if any."""
        key = SessionSpec("live", kicad_socket=socket).key()
        with self._lock:
            sid = self._keys.get(key)
            return sid if sid in self._sessions else None

    # ---- activity and shutdown
    def busy_sessions(self) -> list[str]:
        """Sessions with a job running, a transaction open or a command queued."""
        ids = self.session_ids()
        with self._lock:
            sessions = dict(self._sessions)
        return [sid for sid in ids if sid in sessions and not sessions[sid].is_idle()]

    def busy(self) -> bool:
        return bool(self.busy_sessions())

    def touch(self) -> None:
        self._last_activity = self.clock()

    def idle_seconds(self) -> float:
        """Seconds since the last activity, or 0 while something keeps the daemon busy."""
        if self.bus.subscriber_count() > 0:
            return 0.0
        with self._lock:
            sessions = list(self._sessions.values())
        if any(not s.is_idle() for s in sessions):
            return 0.0
        return max(0.0, self.clock() - self._last_activity)

    def request_shutdown(self) -> None:
        """Start the shutdown sequence on its own thread (the caller may be an HTTP handler)."""
        with self._lock:
            if self._shutdown_started:
                return
            self._shutdown_started = True
            self.shutting_down = True
        threading.Thread(target=self._shutdown_sequence, name="copperlint-shutdown", daemon=True).start()

    def _shutdown_sequence(self) -> None:
        self.bus.close()
        with self._lock:
            sessions = list(self._sessions.items())
        for _sid, s in sessions:
            try:
                s.close()
            except Exception:  # noqa: BLE001 - keep closing the others
                pass
        for hook in self.before_exit:
            try:
                hook()
            except Exception:  # noqa: BLE001 - the daemon stops anyway
                pass
        if self.on_shutdown is not None:
            self.on_shutdown()
