"""``BoardSession``: one open board in the daemon (live KiCad, offline file, or a saved report).

Every bridge, ``Session`` and ``Transaction`` call runs on the session's own worker thread (kipy's socket
and ``Session`` are not thread-safe); public methods marshal there and wait. Reads (info, report,
components, facts) are answered from the last snapshot and never wait for KiCad.

Write path, in order: action resolution on an ``Evaluator`` (pure, ``solver.actions``) -> full lint of
the predicted placement -> one ``Step`` (footprint transforms, plus overlay markers when shown) -> the
open transaction of the same actor, else an automatic transaction (begin, step, commit with the HARD
gate). A human write while an agent's transaction is open is refused (``transaction_open``). Agent writes
wait for a busy KiCad up to ``busy_wait_s``; human writes that meet a busy KiCad are queued and retried.

Between commands the worker polls footprint poses (debounced), keeps the report current, detects user
edits (they become session holds) and undo of copperlint's steps (``revert_detected``), watches files
(offline board, intent), retries queued commands and commits idle transactions.

Offline mode runs the same code over a ``ModelBackend`` (the board file in memory, patched by the text
writer); nothing is written until ``export_copy``, which writes a new folder and never the source file.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import itertools
import json
import logging
import math
import os
import queue
import shutil
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final

import numpy as np

from copperlint.bridge.kicad_ipc.bridge import Bridge
from copperlint.bridge.kicad_ipc.port import (
    Backend,
    BridgeError,
    BusyEvent,
    BusyTimeout,
    CommitFailed,
    CopperSignature,
    CreatedItem,
    Disconnected,
    FootprintTransform,
    KiCadBusy,
    OverlayCircle,
    Refused,
    RetryPolicy,
    Step,
    StepResult,
    is_overlay_layer_name,
)
from copperlint.core.geometry import through_board, to_board
from copperlint.core.model import (
    BoardStatic,
    Placement,
    fab_hash,
    intent_hash,
    routing_hash,
    state_hash,
    static_hash,
)
from copperlint.core.units import mdeg_to_deg, mm_to_nm, nm_to_mm
from copperlint.daemon import kicad_link
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.jobs import Job, JobRegistry
from copperlint.daemon.service import PlannerInputs
from copperlint.daemon.views import (
    delta_view,
    natural_key,
    pose_view,
    score_key,
    score_view,
    violation_diff,
)
from copperlint.daemon.watcher import Backoff, BoxWatch, Debouncer, placement_interval
from copperlint.intent import corrections
from copperlint.intent.found import found_placement
from copperlint.io.kicad_file.reader import ReadError, ReadResult, parse_board
from copperlint.rules.base import Move, holds_routing
from copperlint.rules.engine import lint
from copperlint.rules.registry import RuleSet
from copperlint.session.transaction import (
    Checkpoint,
    CommitOutcome,
    LiveState,
    RevertDetected,
    RollbackOutcome,
    Session,
    SessionLog,
    Transaction,
    TransactionError,
    TxState,
)
from copperlint.solver.actions import Resolution, frozen_rows, resolve_actions
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.place_map import MAP_PITCHES_NM, MapRequest, map_evaluator, placement_map

__all__ = ["BoardOptions", "BoardSession", "create_session", "jobs"]

_log = logging.getLogger("copperlint.daemon.board")

JsonDict = dict[str, Any]
BackendFactory = Callable[[], Backend]
Emit = Callable[[str, JsonDict], None]

NO_RETRY: Final = RetryPolicy(initial_delay=0.05, max_total=0.0)
"""One attempt; a busy reply raises ``BusyTimeout`` at once (polls, first try of a UI write)."""
LINT_LOCK: Final = threading.RLock()
"""Lints of all board sessions run one at a time (component-knowledge cache writes are shared)."""
_MAP_PREDICT_CELLS: Final = 600
"""Cells one map call prices by default, nearest first (about 6 ms a cell on a complex outline)."""
MARKER_RADIUS_NM: Final = {"HARD": 1_000_000, "SOFT": 600_000}
MARKER_WIDTH_NM: Final = 100_000
WINDOW_TTL_S: Final = 90.0
"""A visible window pings every 30 s; one that is silent for 3 pings is gone."""
REPORT_LRU: Final = 8
HUMAN_PRIORITY, AGENT_PRIORITY, TICK_PRIORITY = 0, 1, 2

jobs = JobRegistry()
"""Daemon-wide job table (ids ``job-<n>``)."""


# --------------------------------------------------------------------------- options


@dataclass(frozen=True)
class BoardOptions:
    poll_min_s: float = 0.5
    poll_max_s: float = 10.0
    full_read_s: float = 10.0
    """Slow periodic full read that catches what bounding boxes cannot show (see ``BoxWatch``)."""
    poll_selection_s: float = 0.25
    static_min_s: float = 30.0
    static_stale_s: float = 10.0
    debounce_s: float = 0.3
    debounce_max_s: float = 2.0
    provisional_after_s: float = 0.3
    max_steps_per_txn: int = 50
    max_steps_per_actor: int = 1000
    busy_wait_s: float = 25.0
    ui_busy_wait_s: float = 0.3
    queue_busy_s: float = 300.0
    queue_retry_s: float = 1.0
    txn_idle_commit_s: float = 600.0
    escalate_non_improving: int = 5
    escalate_rollbacks: int = 3
    overlays_top: int = 50
    auto_refresh_overlays: bool = True
    copper_poll: bool = True
    """Watch tracks, vias, zones, the outline and nets (``CopperSignature``) and re-lint when they change."""
    copper_min_s: float = 2.0
    copper_max_s: float = 30.0
    copper_cost_factor: float = 20.0
    """The copper poll waits ``copper_cost_factor`` times the last read's duration (clamped to
    ``copper_min_s`` .. ``copper_max_s``), so it uses about 5 % of KiCad's time on any board size."""
    copper_debounce_s: float = 1.0
    copper_debounce_max_s: float = 6.0
    auto_refresh_overlays_on_edit: bool = False
    """Opt-in: redraw shown overlays after the user's own edits. Off by default because every redraw is
    one more undo entry that Ctrl+Z reaches before the user's edit, and a new commit drops the redo stack."""
    overlay_edit_settle_s: float = 3.0
    overlay_edit_min_gap_s: float = 10.0
    kicad_cli: str = ""
    project_exclusions: bool = True
    file_poll_s: float = 2.0
    hold_restore_s: float = 24 * 3600.0
    reconnect_start_s: float = 2.0
    reconnect_cap_s: float = 10.0
    call_timeout_s: float = 300.0

    @staticmethod
    def from_config(cfg: Any) -> BoardOptions:
        return BoardOptions(
            poll_min_s=float(cfg.poll_placements_min_s),
            poll_max_s=float(cfg.poll_placements_max_s),
            full_read_s=float(cfg.poll_placements_max_s),
            poll_selection_s=float(cfg.poll_selection_s),
            static_min_s=float(cfg.poll_static_min_s),
            debounce_s=float(cfg.debounce_ms) / 1000.0,
            max_steps_per_txn=int(cfg.mcp_max_steps_per_txn),
            max_steps_per_actor=int(cfg.mcp_max_steps_per_session),
            busy_wait_s=float(cfg.mcp_busy_wait_s),
            queue_busy_s=float(cfg.ui_queue_busy_minutes) * 60.0,
            txn_idle_commit_s=float(cfg.mcp_txn_idle_commit_minutes) * 60.0,
            escalate_non_improving=int(cfg.mcp_escalate_non_improving),
            escalate_rollbacks=int(cfg.mcp_escalate_rollbacks),
            overlays_top=int(cfg.overlays_top),
            auto_refresh_overlays=bool(cfg.overlays_auto_refresh_on_step),
            copper_poll=bool(getattr(cfg, "poll_copper", True)),
            copper_min_s=float(getattr(cfg, "poll_copper_min_s", 2.0)),
            copper_max_s=float(getattr(cfg, "poll_copper_max_s", 30.0)),
            auto_refresh_overlays_on_edit=bool(getattr(cfg, "overlays_auto_refresh_on_edit", False)),
            kicad_cli=str(cfg.kicad_cli or ""),
            project_exclusions=bool(getattr(cfg, "project_exclusions", True)),
        )


# --------------------------------------------------------------------------- helpers


def _frozen_counts(res: Any) -> dict[str, int]:
    """Parts the placer kept in place, by reason (``locked``, ``held``, ``routed_copper``, ...)."""
    out: dict[str, int] = {}
    for reasons in res.constraints.reasons:
        for r in reasons:
            out[r] = out.get(r, 0) + 1
    return dict(sorted(out.items()))


def is_agent(actor: str) -> bool:
    return actor.startswith("agent:")


def board_key(path: str) -> str:
    """First 16 hex of sha256 of the normalised absolute board path (session-log folder name)."""
    norm = os.path.normcase(os.path.realpath(path))
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _utc_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.UTC)


def _iso(t: _dt.datetime) -> str:
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _refusal_code(reason: str) -> str:
    return {
        "unknown_footprint": "unknown_component",
        "not_created_by_copperlint": "item_mismatch",
        "rule_area_name": "bad_shape",
        "rule_area_layer": "layer_not_allowed",
        "action_not_allowed": "invalid_arguments",
    }.get(reason, reason)


@dataclass
class _Cmd:
    priority: int
    seq: int
    fn: Callable[[], Any] = field(compare=False)
    fut: Future[Any] = field(compare=False)

    def __lt__(self, other: _Cmd) -> bool:
        return (self.priority, self.seq) < (other.priority, other.seq)


@dataclass
class _Queued:
    n: int
    fn: Callable[[], JsonDict]
    deadline: float
    next_try: float


@dataclass
class _Prep:
    resolution: Resolution
    before: Mapping[str, Any]
    after: Mapping[str, Any]
    final: Placement
    locks: tuple[int, ...]


class _Stop(Exception):
    pass


class _PlaceCancelled(Exception):
    """A placer job was cancelled before its step started."""


# --------------------------------------------------------------------------- the session


class BoardSession:
    """See the module docstring. Construct with ``create_session`` or the ``live`` / ``offline`` /
    ``report_only`` class methods."""

    def __init__(
        self,
        sid: str,
        mode: str,
        *,
        emit: Emit | None = None,
        data_dir: Path | None = None,
        tmp_dir: Path | None = None,
        options: BoardOptions | None = None,
        backend_factory: BackendFactory | None = None,
        board_path: Path | None = None,
        intent_path: Path | None = None,
        fab: str | None = None,
        report_path: Path | None = None,
        job_registry: JobRegistry | None = None,
        ruleset: RuleSet | None = None,
        knowledge: Any = None,
        config: Any = None,
        clock: Callable[[], float] = time.monotonic,
        bridge_sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if mode not in ("live", "offline", "report"):
            raise ServiceError("invalid_arguments", f"unknown session mode {mode!r}")
        self.sid = sid
        self.mode = mode
        self._emit_fn = emit
        self._opts = options or BoardOptions()
        self._clock = clock
        self._sleep = bridge_sleep
        self._jobs = job_registry or jobs
        self._data_dir = Path(data_dir) if data_dir is not None else None
        self._tmp_dir = Path(tmp_dir) if tmp_dir is not None else None
        self._backend_factory = backend_factory
        self._board_path = Path(board_path) if board_path is not None else None
        self._intent_path = Path(intent_path) if intent_path is not None else None
        self._fab_spec = fab
        self._report_path = Path(report_path) if report_path is not None else None
        self._knowledge = knowledge
        self._config = config
        """The daemon's ``Config``, read at each use: a limit changed in the window applies at once."""
        self._ruleset_arg = ruleset
        # worker state ------------------------------------------------------
        self._q: queue.PriorityQueue[_Cmd] = queue.PriorityQueue()
        self._seq = itertools.count()
        self._worker: threading.Thread | None = None
        self.worker_ident: int | None = None
        self._stopping = False
        self._closed = False
        self._worker_gone = False
        self._bridge: Bridge | None = None
        self._backend: Backend | None = None
        self._session: Session | None = None
        self._log: SessionLog | None = None
        self._text = ""
        self._read: ReadResult | None = None
        self._static_at = 0.0
        self._static_read_s = 0.0
        self._facts: Mapping[str, Any] = {}
        self._hashes: tuple[str, str, str, str] = ("", "", "", "")  # static, routing, intent, fab
        self._facts_key: tuple[str, str] | None = None
        self._intent_doc: Mapping[str, Any] = {}
        self._lint_intent: Mapping[str, Any] = {}
        """What the rules see: ``_intent_doc`` plus the project's DRC exclusions as approved exempt pairs."""
        self.exclusion_notes: list[str] = []
        self._overlay_layers: list[str] = []
        self._fab_doc: Mapping[str, Any] = {}
        self._intent_sig: tuple[int, int] | None = None
        self._ruleset: RuleSet | None = None
        self._live: LiveState | None = None
        self._report: Mapping[str, Any] = {}
        self._reports: OrderedDict[str, Mapping[str, Any]] = OrderedDict()
        self._evaluator: tuple[str, Evaluator] | None = None
        self._map_cache: tuple[str, JsonDict] | None = (
            None  # the last map answer, by placement hash + request
        )
        self._map_ev: tuple[str, Evaluator] | None = None  # the colour map's evaluator, by placement hash
        self._map_job: tuple[str, Job] | None = None  # the running large-map job, by request key
        self._last_lint_s = 0.0
        self.stats: dict[str, int] = {
            "lints": 0,
            "polls": 0,
            "static_reads": 0,
            "box_polls": 0,
            "copper_polls": 0,
            "copper_changes": 0,
            "overlay_auto_refreshes": 0,
        }
        self.copper_last_ms = 0.0
        """Duration of the last copper signature read, for ``info`` and for tuning."""
        self._box_interval = self._opts.poll_min_s
        self._tx_owner: str | None = None
        self._agent_locks: set[str] = set()
        self._held_on_purpose: set[str] = set()  # held through the hold action, not by a drag
        self._marks_seen: tuple[frozenset[str], frozenset[str]] | None = None  # held, locked
        self._serves: tuple[str, list[JsonDict]] | None = None
        self._home: tuple[Any, dict[str, JsonDict]] | None = None
        """Footprint uuids an agent's lock action holds (offline), for the refusal message only."""
        self._tx_auto = False
        self._tx_last = 0.0
        self._tx_score_before: JsonDict | None = None
        self._tx_interrupted = False
        self._cp_actor: dict[int, str] = {}
        self._revert_notices: dict[str, JsonDict] = {}
        self._paused = False
        self._escalated = False
        self._esc: dict[str, list[int]] = {}
        self._actor_steps: dict[str, int] = {}
        self._approve_commits = False
        """Set by the person for this session only (not saved): agent commits wait for them."""
        self._pending: JsonDict | None = None
        """What the person sees of the commit that waits (``session.open_transaction`` is ``PENDING``)."""
        self._tx_note: str | None = None
        self._history_note: str | None = None
        self._asm_notes: dict[str, str | None] = {}
        self._asm_txn: int | None = None
        """The waiting commit when it is an assembly step's."""
        self._wait_from: float | None = None
        """When the waiting commit began to wait."""
        self._pending_release: tuple[str, ...] = ()
        """Holds a waiting assembly step ended: restored unless the person accepts it."""
        self._limit_steps: dict[str, int] = {}
        self._limit_since: dict[str, float] = {}
        self._limit_stall: dict[str, int] = {}
        self._limits_hit: dict[str, JsonDict] = {}
        self._overlay_shown = False
        self._overlay_state: str | None = None
        self._connection = "offline" if mode == "offline" else ("report" if mode == "report" else "connected")
        self._box_watch = BoxWatch(full_every=self._opts.full_read_s)
        self._debounce = Debouncer(self._opts.debounce_s, self._opts.debounce_max_s)
        self._copper_deb = Debouncer(self._opts.copper_debounce_s, self._opts.copper_debounce_max_s)
        self._copper_busy = Backoff(self._opts.copper_min_s, 2.0, self._opts.copper_max_s)
        self._copper_retry: str | None = None
        self._next_copper = 0.0
        self._overlay_auto = self._opts.auto_refresh_overlays_on_edit
        self._overlay_due: float | None = None
        self._overlay_last_auto = -1e9
        self._busy_backoff = Backoff(self._opts.poll_min_s, 2.0, 5.0)
        self._reconnect = Backoff(self._opts.reconnect_start_s, 1.5, self._opts.reconnect_cap_s)
        self._next_poll = 0.0
        self._next_sel = 0.0
        self._next_file = 0.0
        self._next_reconnect = 0.0
        self._next_static = 0.0
        self._active_until = 0.0
        self._visible_windows: dict[str, float] = {}
        """Visible windows by id and last ping time; silent past ``WINDOW_TTL_S`` means gone."""
        self._selection: tuple[str, ...] = ()
        self._select_echo: tuple[tuple[str, ...], float] | None = None
        self._schematic_open: bool | None = None
        self._next_schematic = 0.0
        self._queued: OrderedDict[int, _Queued] = OrderedDict()
        self._queued_seq = itertools.count(1)
        self._drc: dict[str, JsonDict] = {}
        self._drc_reports: dict[str, Mapping[str, Any]] = {}
        self._drc_running: str | None = None
        self._place_running: str | None = None
        self._previews: dict[str, _PreviewRec] = {}
        self._hand_previews: dict[str, str] = {}  # placer preview job to the hand root it suggests for
        """Previews a person has not yet applied or discarded (placer jobs, assembly steps), by key."""
        self._asm_overlays: set[str] = set()
        """Overlay items of the assembly plan (regions, bodies); the lint markers never delete them."""
        self._board_sig: tuple[int, int] | None = None
        self._base_file_changed = False
        self._uuid_diff_seen: frozenset[str] | None = None
        self._history: deque[JsonDict] = deque(maxlen=500)
        self._hist_seq = itertools.count(1)
        self._snap_lock = threading.Lock()
        self._snap_info: JsonDict = {}
        self._snap_components: list[JsonDict] = []
        self._snap_static: tuple[BoardStatic, Placement, Any] | None = None
        self._svg_cache: OrderedDict[tuple[Any, ...], str] = OrderedDict()
        self._start()

    # ================================================================== worker plumbing

    def _start(self) -> None:
        self._worker = threading.Thread(target=self._run, name=f"copperlint-board-{self.sid}", daemon=True)
        self._worker.start()
        try:
            self._call(self._attach, HUMAN_PRIORITY)
        except BaseException:
            self._stopping = True
            self._q.put(_Cmd(-1, next(self._seq), lambda: None, Future()))
            raise

    def _run(self) -> None:
        self.worker_ident = threading.get_ident()
        try:
            self._loop()
        finally:
            self._worker_gone = True
            self._fail_pending()

    def _fail_pending(self) -> None:
        """The worker has stopped: every command still queued fails at once instead of timing out."""
        while True:
            try:
                cmd = self._q.get_nowait()
            except queue.Empty:
                return
            if cmd.fut.set_running_or_notify_cancel():
                cmd.fut.set_exception(ServiceError("unknown_session", f"session {self.sid} is closed"))

    def _loop(self) -> None:
        while True:
            timeout = 0.05
            if not self._stopping and self._read is not None or self.mode == "report":
                timeout = max(0.0, min(self._next_due() - self._clock(), 0.25))
            try:
                cmd = self._q.get(timeout=timeout)
            except queue.Empty:
                cmd = None
            if cmd is not None:
                if not cmd.fut.set_running_or_notify_cancel():
                    continue
                try:
                    cmd.fut.set_result(cmd.fn())
                except _Stop:
                    cmd.fut.set_result(None)
                    return
                except BaseException as exc:  # noqa: BLE001 - handed to the caller
                    cmd.fut.set_exception(exc)
                if not self._q.empty():
                    continue
            if self._stopping:
                if self._q.empty():
                    return
                continue
            if self._read is not None and self._clock() >= self._next_due():
                try:
                    self._tick()
                except Exception:  # noqa: BLE001 - the watcher must never die
                    _log.exception("watcher tick failed in session %s", self.sid)

    def _call(self, fn: Callable[[], Any], priority: int = AGENT_PRIORITY) -> Any:
        if threading.get_ident() == self.worker_ident:
            return fn()
        if self._closed or self._worker_gone:
            raise ServiceError("unknown_session", f"session {self.sid} is closed")
        fut: Future[Any] = Future()
        self._q.put(_Cmd(priority, next(self._seq), fn, fut))
        if self._worker_gone:  # the worker stopped between the check and the put
            self._fail_pending()
        try:
            return fut.result(timeout=self._opts.call_timeout_s)
        except TimeoutError as exc:
            raise ServiceError(
                "kicad_busy", "the board session did not answer in time", retryable=True
            ) from exc

    def _emit(self, type_: str, **data: Any) -> None:
        if self._emit_fn is not None:
            try:
                self._emit_fn(type_, data)
            except Exception:  # noqa: BLE001
                _log.exception("event emit failed")

    @contextmanager
    def _errors(self) -> Iterator[None]:
        """Map bridge / transaction errors to ``ServiceError``."""
        try:
            yield
        except ServiceError:
            raise
        except Refused as exc:
            refs = self._refs_of(exc.items)
            raise ServiceError(
                _refusal_code(exc.reason), exc.detail, details={"refs": refs, "ids": list(exc.items)}
            ) from exc
        except BusyTimeout as exc:
            raise ServiceError(
                "kicad_busy", str(exc), details={"retry_after_s": 2.0}, retryable=True
            ) from exc
        except (Disconnected, CommitFailed) as exc:
            if isinstance(exc, Disconnected):
                self._set_connection("disconnected")
            raise ServiceError("not_connected", str(exc), details={"connection": self._connection}) from exc
        except RevertDetected as exc:
            self._on_revert(exc.checkpoint)
            raise ServiceError(
                "revert_detected", str(exc), details={"checkpoint": exc.checkpoint.id}
            ) from exc
        except TransactionError as exc:
            raise ServiceError("no_transaction", str(exc)) from exc
        except BridgeError as exc:
            raise ServiceError("unavailable", str(exc)) from exc

    # ================================================================== attach / static model

    def _attach(self) -> None:
        if self.mode == "report":
            self._attach_report()
            return
        self._ruleset = self._ruleset_arg or _default_ruleset()
        self._load_documents()
        if self.mode == "offline":
            assert self._board_path is not None
            self._backend_factory = self._offline_factory(self._board_path)
        if self._backend_factory is None:
            raise ServiceError("unavailable", "live sessions need a KiCad connection")
        self._backend = self._backend_factory()
        self._bridge = self._make_bridge(self._backend)
        with self._errors():
            path = self._bridge.board_path() if self.mode == "live" else str(self._board_path)
            self._board_path = Path(path) if path else self._board_path
            key = board_key(str(self._board_path or f"live:{self.sid}"))
            log_dir = (
                (self._data_dir or Path(os.environ.get("TEMP", "/tmp")) / "copperlint") / "sessions" / key
            )
            stamp = _utc_now().strftime("%Y%m%dT%H%M%S")
            self._log = SessionLog(log_dir / f"{stamp}-{self.sid}.jsonl")
            self._log.append("attach", mode=self.mode, board=str(self._board_path or ""))
            self._session = Session(self._bridge, self._log, self._hard_count)
            self._read_static()
            self._session.reset_known()
            self._restore_holds(log_dir)
            self._bridge.adopt_created(self._adopt_candidates(log_dir))
            self._refresh_overlay_layers()
            self._update_current(self._session.live(), source="initial")
            self._warm_evaluator()
        if self.mode == "live":
            self._read_schematic()
            self._publish_snapshot()
        if self.mode == "offline" and self._board_path is not None:
            self._board_sig = _file_sig(self._board_path)
        self._next_poll = self._clock() + self._opts.poll_min_s

    def _refresh_overlay_layers(self) -> None:
        """The enabled layers copperlint may draw on, for the overlay layer picker (``overlays.layers``)."""
        assert self._bridge is not None
        try:
            names = [n for n in self._bridge.enabled_layers() if is_overlay_layer_name(n)]
        except BridgeError:
            return

        def order(n: str) -> tuple[int, int, str]:
            if n.startswith("User.") and n[5:].isdigit():
                return (0, int(n[5:]), n)
            return (1, 0, n)

        self._overlay_layers = sorted(names, key=order)

    def suggested_overlay_layer(self) -> str | None:
        """The layer to draw on when the user has not chosen one: the first enabled ``User.N``, else
        ``Eco1.User``. Only a suggestion: copperlint never enables or renames a layer to get one."""
        users = [n for n in self._overlay_layers if n.startswith("User.") and n[5:].isdigit()]
        if users:
            return users[0]
        return "Eco1.User" if "Eco1.User" in self._overlay_layers else None

    def _attach_report(self) -> None:
        assert self._report_path is not None
        try:
            doc = json.loads(self._report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ServiceError("bad_path", f"cannot read report: {exc}") from exc
        if not isinstance(doc, dict) or not str(doc.get("schema", "")).startswith("copperlint/report@"):  # pyright: ignore[reportUnknownMemberType]
            raise ServiceError("bad_path", "not a copperlint report (schema copperlint/report@N expected)")
        self._report = doc  # pyright: ignore[reportUnknownVariableType]
        self._remember_report(self._report)
        self._publish_snapshot()

    def _offline_factory(self, path: Path) -> BackendFactory:
        from copperlint.bridge.model_backend import ModelBackend

        def make() -> Backend:
            try:
                return ModelBackend(path)
            except (OSError, UnicodeDecodeError, ReadError) as exc:
                raise ServiceError("bad_path", f"cannot read board {path}: {exc}") from exc

        return make

    def _make_bridge(self, backend: Backend) -> Bridge:
        return Bridge(
            backend,
            retry=RetryPolicy(max_total=max(0.0, self._opts.busy_wait_s - 5.0)),
            on_busy=self._on_busy,
            sleep=self._sleep,
        )

    def _load_documents(self) -> None:
        from copperlint.pipeline import PipelineError, load_fab, load_intent

        intent = self._intent_path
        if intent is None and self._board_path is not None:
            default = self._board_path.parent / "copperlint" / "design_intent.yaml"
            if default.is_file():
                intent = default
                self._intent_path = default
        try:
            self._intent_doc = load_intent(intent)
            fab_spec = self._fab_spec
            if fab_spec is None:
                proj = self._intent_doc.get("project")
                if isinstance(proj, Mapping) and isinstance(proj.get("fab_profile"), str):  # pyright: ignore[reportUnknownMemberType]
                    fab_spec = str(proj["fab_profile"])  # pyright: ignore[reportUnknownArgumentType]
            self._fab_doc = load_fab(fab_spec)
        except PipelineError as exc:
            raise ServiceError("bad_path", str(exc)) from exc
        self._lint_intent = self._intent_doc
        self._intent_sig = _file_sig(intent) if intent is not None else None

    def _read_static(self) -> None:
        """Re-read static board, routing and outline from the board text; facts only when they change."""
        from copperlint.pipeline import board_facts_provider

        assert self._bridge is not None and self._ruleset is not None
        t0 = self._clock()
        sig = self._copper_baseline()
        text = self._bridge.board_text()
        try:
            read = parse_board(text)
        except ReadError as exc:
            raise ServiceError("unavailable", f"cannot read the board: {exc}") from exc
        self._static_read_s = self._clock() - t0
        self._text, self._read = text, read
        if sig is not None:
            # the copper watch compares with the board as first read, not with whatever it first polls: an
            # outline drawn while the window was hidden is a change, not the starting point
            self._copper_deb.reset(sig)
        self._static_at = self._clock()
        self.stats["static_reads"] += 1
        sh, rh = static_hash(read.static), routing_hash(read.routing)
        self._apply_project_exclusions(read.static)
        self._hashes = (sh, rh, intent_hash(self._lint_intent), fab_hash(self._fab_doc))
        if self._facts_key != (sh, rh) or not self._facts:
            with LINT_LOCK:
                provider = board_facts_provider(text, read, self._knowledge)
                self._facts = provider(read.static, read.placement, read.routing, self._lint_intent)
            self._facts_key = (sh, rh)
        self._evaluator = None
        self._map_ev = None
        self._map_cache = None
        self._snap_static = None
        if self._log is not None:
            self._log.append(
                "static_read", seconds=round(self._static_read_s, 3), footprints=len(read.static.footprints)
            )

    def _copper_baseline(self) -> str | None:
        """The copper signature just before the first static read of a live session that watches copper.

        Only the first: later reads (the periodic one) do not lint, so the watch must still see their
        changes as changes."""
        if self.mode != "live" or not self._opts.copper_poll or self._bridge is None:
            return None
        if self._copper_deb.known is not None:
            return None
        try:
            with self._bridge.using_retry(NO_RETRY):
                return self._bridge.copper_signature().digest
        except BridgeError:  # busy or no signature: keep the old baseline; the board read decides the rest
            return None

    def _apply_project_exclusions(self, static: BoardStatic) -> None:
        """Same as ``pipeline.lint_board``: courtyard overlaps the author excluded in the ``.kicad_pro``
        beside the board become approved exempt pairs of the overlap rule (config ``project_exclusions``)."""
        self._lint_intent = self._intent_doc
        self.exclusion_notes = []
        if not self._opts.project_exclusions or self._board_path is None or self.mode == "report":
            return
        from copperlint.io.kicad_file.project_exclusions import (
            apply_to_intent,
            load_exclusions,
            resolve_exclusions,
        )

        outcome = resolve_exclusions(static, load_exclusions(self._board_path))
        self._lint_intent = apply_to_intent(self._intent_doc, outcome)
        self.exclusion_notes = outcome.notes()

    def _refresh_static_if_old(self) -> None:
        if self.mode == "live" and self._clock() - self._static_at > self._opts.static_stale_s:
            self._read_static()

    # ================================================================== model and lint

    @property
    def _static(self) -> BoardStatic:
        assert self._read is not None
        return self._read.static

    def _placement_of(self, live: LiveState) -> Placement:
        assert self._read is not None
        static, base = self._read.static, self._read.placement
        ox, oy = static.origin
        by = live.by_uuid()
        n = len(static.footprints)
        x, y = base.x.copy(), base.y.copy()
        rot, side, locked = base.rot.copy(), base.side.copy(), base.locked.copy()
        for i, fp in enumerate(static.footprints):
            p = by.get(fp.fp_uuid)
            if p is None:
                continue
            x[i], y[i], rot[i], side[i], locked[i] = p.x - ox, p.y - oy, p.rot, int(p.side), p.locked
        del n
        return Placement(x=x, y=y, rot=rot, side=side, locked=locked, outline=base.outline)

    def _state_hash(self, placement: Placement) -> str:
        assert self._ruleset is not None
        sh, rh, ih, fh = self._hashes
        return state_hash(sh, placement, ih, fh, self._ruleset.state_version, rh)

    def _lint(self, placement: Placement, *, external: Sequence[Mapping[str, Any]] = ()) -> Mapping[str, Any]:
        h = self._state_hash(placement)
        if not external and h in self._reports:
            self._reports.move_to_end(h)
            return self._reports[h]
        assert self._read is not None and self._ruleset is not None
        t0 = self._clock()
        with LINT_LOCK:
            report = lint(
                self._read.static,
                placement,
                self._read.routing,
                self._lint_intent,
                self._fab_doc,
                self._ruleset,
                generated_at=_iso(_utc_now()),
                session=self.sid,
                facts=self._facts,
                external=external,
            )
        self._last_lint_s = self._clock() - t0
        self.stats["lints"] += 1
        if not external:
            self._remember_report(report)
        return report

    def _remember_report(self, report: Mapping[str, Any]) -> None:
        h = str(report["body"]["state_hash"])
        with self._snap_lock:
            self._reports[h] = report
            self._reports.move_to_end(h)
            while len(self._reports) > REPORT_LRU:
                self._reports.popitem(last=False)

    def _report_for(self, live: LiveState) -> Mapping[str, Any]:
        return self._lint(self._placement_of(live))

    def _hard_count(self, live: LiveState) -> int:
        """``HardCounter`` for the transaction gate: native HARD count (no DRC) of the live state."""
        uuids = {p.uuid for p in live.poses}
        if uuids != {fp.fp_uuid for fp in self._static.footprints}:
            self._maybe_reread_for_uuids(uuids)
        return int(self._report_for(live)["body"]["summary"]["hard"])

    def _maybe_reread_for_uuids(self, uuids: set[str]) -> None:
        diff = frozenset(uuids ^ {fp.fp_uuid for fp in self._static.footprints})
        if diff and diff != self._uuid_diff_seen:
            self._uuid_diff_seen = diff
            self._read_static()
            rest = frozenset(uuids ^ {fp.fp_uuid for fp in self._static.footprints})
            if rest and self._log is not None:
                self._log.append("uuid_mismatch", count=len(rest))
            self._uuid_diff_seen = rest if rest else diff

    def _evaluator_now(self) -> Evaluator:
        assert self._read is not None and self._ruleset is not None and self._live is not None
        placement = self._placement_of(self._live)
        h = self._state_hash(placement)
        if self._evaluator is None or self._evaluator[0] != h:
            with LINT_LOCK:
                ev = Evaluator(
                    self._read.static,
                    placement,
                    self._read.routing,
                    self._lint_intent,
                    self._fab_doc,
                    self._ruleset,
                    self._facts,
                )
            self._evaluator = (h, ev)
        return self._evaluator[1]

    def _warm_evaluator(self) -> None:
        """Build the evaluator now so the first preview does not pay for it."""
        try:
            self._evaluator_now()
        except Exception:  # noqa: BLE001 - a failed warm-up only means the first preview builds it
            if self._log is not None:
                self._log.append("evaluator_warmup_failed")

    def _adopt_evaluator(self, ev: Evaluator) -> None:
        """Keep the evaluator an apply advanced as the session's evaluator when it describes the board now
        (saves building one from scratch for the next preview)."""
        if self._live is None:
            return
        h = self._state_hash(self._placement_of(self._live))
        if self._state_hash(ev.placement) == h:
            self._evaluator = (h, ev)

    def _update_current(
        self, live: LiveState, *, source: str, provisional_from: LiveState | None = None
    ) -> None:
        """Make ``live`` the current state: report, history, snapshot, events."""
        if (
            provisional_from is not None
            and self._last_lint_s > self._opts.provisional_after_s
            and self._evaluator is not None
        ):
            self._emit_provisional(provisional_from, live)
        self._live = live
        self._debounce.reset(live.hash)
        report = self._report_for(live)
        changed = not self._report or report["body"]["state_hash"] != self._report["body"]["state_hash"]
        self._report = report
        body = report["body"]
        score = score_view(body["summary"])
        if changed or source == "initial":
            self._history.append(
                {
                    "seq": next(self._hist_seq),
                    "state_hash": body["state_hash"],
                    "hard": score["hard"],
                    "hard_magnitude_mm": score["hard_magnitude_mm"],
                    "soft_cost": score["soft_cost"],
                    "source": source,
                    "t": _iso(_utc_now()),
                    **({"note": self._history_note} if self._history_note else {}),
                }
            )
            self._emit(
                "state",
                state_hash=body["state_hash"],
                placement_hash=live.hash,
                score=score,
                source=source,
                exact=True,
            )
            self._emit(
                "report", state_hash=body["state_hash"], body_hash=report["envelope"]["body_hash"], drc=False
            )
        self._publish_snapshot()

    def _emit_provisional(self, before: LiveState, after: LiveState) -> None:
        assert self._evaluator is not None
        ev = self._evaluator[1].fork()
        placement = self._placement_of(after)
        old = ev.placement
        rows = [
            i
            for i in range(placement.n)
            if (int(old.x[i]), int(old.y[i]), int(old.rot[i]), int(old.side[i]))
            != (int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i]))
        ]
        if not rows:
            return
        ev.apply(
            Move(
                rows=tuple(rows),
                x=tuple(int(placement.x[i]) for i in rows),
                y=tuple(int(placement.y[i]) for i in rows),
                rot=tuple(int(placement.rot[i]) for i in rows),
                side=tuple(int(placement.side[i]) for i in rows),
            )
        )
        s = ev.score()
        self._emit(
            "state",
            state_hash=self._state_hash(placement),
            placement_hash=after.hash,
            score={
                "hard": s.hard_count,
                "hard_magnitude_mm": nm_to_mm(s.hard_magnitude),
                "soft_cost": round(s.soft, 6),
            },
            source="user",
            exact=False,
        )
        del before

    # ================================================================== snapshot (reads)

    def _emit_mark_change(self) -> None:
        """Holds and KiCad locks show in the assembly views: an ``assembly`` event (``holds: true``) when
        either set changed since the last published snapshot."""
        if self._session is None or self._live is None:
            return
        marks = (self._session.held(), frozenset(p.uuid for p in self._live.poses if p.locked))
        seen, self._marks_seen = self._marks_seen, marks
        if seen is not None and seen != marks:
            self._emit("assembly", holds=True)

    def _publish_snapshot(self) -> None:
        info = self._build_info()
        comps = self._build_components() if self._read is not None and self._live is not None else []
        with self._snap_lock:
            self._snap_info = info
            self._snap_components = comps
            if self._read is not None and self._live is not None:
                self._snap_static = (self._read.static, self._placement_of(self._live), self._read.routing)
        self._emit_mark_change()  # after the snapshot: a reader of the event sees the new holds

    def _routing_rules(self) -> frozenset[str]:
        """Soft rules that read copper (tracks, vias, zones) or hold copper-dependent findings fixed."""
        if self._ruleset is None:
            return frozenset()
        return frozenset(
            r.id for r in self._ruleset.rules if r.tier == "SOFT" and (r.needs or holds_routing(r))
        )

    def _moved_refs(self, placement: Placement) -> list[str]:
        """Refs of footprints whose pose differs from the board as it was read: their routed copper still
        sits where the part was."""
        if self._read is None:
            return []
        base = self._read.placement
        moved = (
            (placement.x != base.x)
            | (placement.y != base.y)
            | (placement.rot != base.rot)
            | (placement.side != base.side)
        )
        refs = [self._read.static.footprints[int(i)].ref for i in moved.nonzero()[0]]
        return sorted(refs, key=natural_key)

    def _stale_routing(
        self, placement: Placement, violations: Sequence[Mapping[str, Any]]
    ) -> JsonDict | None:
        """Routing-derived findings on moved parts: ``{refs, count, cost, ids}`` or None when there are none.
        A reporting aid only: the findings stay in the report and in every total."""
        moved = set(self._moved_refs(placement))
        rules = self._routing_rules()
        if not moved or not rules:
            return None
        hits = [v for v in violations if v["rule"] in rules and moved & set(v.get("refs", []))]
        if not hits:
            return None
        return {
            "count": len(hits),
            "cost": round(math.fsum(float(v.get("cost") or 0.0) for v in hits), 6),
            "refs": sorted({r for v in hits for r in v.get("refs", []) if r in moved}, key=natural_key),
            "ids": [v["id"] for v in hits],
        }

    def _movable_count(self, held: frozenset[str]) -> int:
        """Footprints that are neither locked in KiCad nor held."""
        live = self._live
        if live is None:
            return 0
        return sum(1 for p in live.poses if not p.locked and p.uuid not in held)

    def _pending_bulk_view(self) -> JsonDict | None:
        pending = self._session.pending_bulk if self._session is not None else None
        if pending is None:
            return None
        return {"count": len(pending.uuids), "refs": self._refs_of(pending.uuids), "at": pending.at}

    def _build_info(self) -> JsonDict:
        body = self._report.get("body", {}) if self._report else {}
        summary = body.get("summary")
        session = self._session
        tx = session.open_transaction if session is not None else None
        static = self._read.static if self._read is not None else None
        live = self._live
        held = session.held() if session is not None else frozenset()
        name = self._board_path.name if self._board_path is not None else ""
        if self.mode == "report" and self._report_path is not None:
            name = self._report_path.name
        overlays = self._overlay_view()
        return {
            "session": self.sid,
            "mode": self.mode,
            "board": {
                "name": name,
                "path": str(self._board_path or self._report_path or ""),
                "footprints": len(static.footprints) if static is not None else 0,
                "nets": len(static.nets) if static is not None else 0,
                "locked": sum(1 for p in live.poses if p.locked) if live is not None else 0,
                "held": len(held),
                "movable": self._movable_count(held),
                "outline_bbox_mm": self._outline_bbox_mm(),
            },
            "pending_bulk_change": self._pending_bulk_view(),
            "connection": self._connection,
            "agents": {
                "paused": self._paused,
                "escalated": self._escalated,
                **({"owner_txn": self._tx_owner} if tx is not None and self._tx_owner else {}),
                "approve_commits": self._approve_commits,
                **({"limits_hit": dict(self._limits_hit)} if self._limits_hit else {}),
            },
            "state_hash": body.get("state_hash"),
            "placement_hash": live.hash if live is not None else None,
            "score": score_view(summary) if summary is not None else None,
            "txn": {**self._txn_view(tx), "owner": self._tx_owner, **self._pending_view(held)}
            if tx is not None
            else None,
            "checkpoints": self._checkpoint_views(10),
            "overlays": overlays,
            "drc": self._drc_view(),
            "base_file_changed": self._base_file_changed,
            "queued_commands": len(self._queued),
            "moved_refs": self._moved_refs(self._placement_of(live)) if live is not None else [],
            "routing_rules": sorted(self._routing_rules()),
            "kicad": {"schematic_open": self._schematic_open},
        }

    def _pending_view(self, held: frozenset[str]) -> JsonDict:
        """``pending`` of the waiting commit, with the parts of it the person moved since (now held)."""
        tx = self._session.open_transaction if self._session is not None else None
        if self._pending is None or tx is None:
            return {}
        mine = set(tx.moved_uuids)
        return {"pending": {**self._pending, "moved_since_refs": self._refs_of(sorted(mine & held))}}

    def _outline_bbox_mm(self) -> list[float] | None:
        if self._read is None:
            return None
        pts = self._read.placement.outline.outer.pts
        if len(pts) == 0:
            return None
        ox, oy = self._read.static.origin
        return [
            nm_to_mm(int(pts[:, 0].min()) + ox),
            nm_to_mm(int(pts[:, 1].min()) + oy),
            nm_to_mm(int(pts[:, 0].max()) + ox),
            nm_to_mm(int(pts[:, 1].max()) + oy),
        ]

    def _checkpoint_views(self, n: int) -> list[JsonDict]:
        if self._session is None:
            return []
        return [{"id": c.id, "label": c.label, "hard": c.hard} for c in self._session.checkpoints[-n:]]

    def _overlay_view(self) -> JsonDict:
        bridge = self._bridge
        count = sum(1 for c in bridge.created_items() if c.kind == "overlay") if bridge is not None else 0
        state = self._report.get("body", {}).get("state_hash") if self._report else None
        return {
            "layer": bridge.overlay_layer if bridge is not None else None,
            "layers": list(self._overlay_layers),
            "count": count,
            "stale": bool(count) and self._overlay_state is not None and self._overlay_state != state,
            "auto": self._overlay_auto,
            "suggested": self.suggested_overlay_layer()
            if bridge is not None and bridge.overlay_layer is None
            else None,
        }

    def _drc_view(self) -> JsonDict:
        if self._drc_running is not None:
            return {"state": "running", "job": self._drc_running}
        state = self._report.get("body", {}).get("state_hash") if self._report else None
        if state in self._drc:
            return {"state": "current", "job": self._drc[state]["job"], "hard": self._drc[state]["hard"]}
        if self._drc:
            return {"state": "stale"}
        return {"state": "none"}

    def _build_components(self) -> list[JsonDict]:
        assert self._read is not None and self._live is not None and self._session is not None
        static = self._read.static
        placement = self._placement_of(self._live)
        ox, oy = static.origin
        held = self._session.held()
        parts = self._facts.get("parts") if isinstance(self._facts.get("parts"), Mapping) else None
        out: list[JsonDict] = []
        for i, fp in enumerate(static.footprints):
            x, y, rot, side = (
                int(placement.x[i]),
                int(placement.y[i]),
                int(placement.rot[i]),
                int(placement.side[i]),
            )
            pts = [to_board(p.pts, x + ox, y + oy, rot, side) for p in fp.courtyard_mount]
            if pts:
                allp = np.concatenate(pts)
                bbox = [
                    nm_to_mm(int(allp[:, 0].min())),
                    nm_to_mm(int(allp[:, 1].min())),
                    nm_to_mm(int(allp[:, 0].max())),
                    nm_to_mm(int(allp[:, 1].max())),
                ]
            else:
                bbox = [nm_to_mm(x + ox)] * 2 + [nm_to_mm(y + oy)] * 2
                bbox = [bbox[0], bbox[2], bbox[1], bbox[3]]
            pkg = fp.package_class
            if parts is not None:
                info = parts.get(fp.key)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                if isinstance(info, Mapping) and isinstance(info.get("package_class"), str):  # pyright: ignore[reportUnknownMemberType]
                    pkg = str(info["package_class"])  # pyright: ignore[reportUnknownArgumentType]
            row: JsonDict = {
                "ref": fp.ref,
                "id": fp.key,
                **pose_view(x + ox, y + oy, rot),
                "side": "bottom" if side else "top",
                "locked": bool(placement.locked[i]),
                "held": fp.fp_uuid in held,
                "bbox_mm": bbox,
                "pkg": pkg,
            }
            value = fp.field("Value")
            if value is not None:
                row["value"] = value
            out.append(row)
        out.sort(key=lambda r: (natural_key(r["ref"]), r["id"]))
        return out

    # ------------------------------------------------------------------ public reads

    def info(self) -> JsonDict:
        with self._snap_lock:
            return json.loads(json.dumps(self._snap_info))

    def report(self, *, drc: bool = False, state_hash: str | None = None) -> Mapping[str, Any]:
        with self._snap_lock:
            if state_hash is not None:
                hit = self._reports.get(state_hash)
                if hit is None:
                    raise ServiceError("cursor_expired", f"no cached report for {state_hash}", retryable=True)
                if drc and state_hash in self._drc_reports:
                    return self._drc_reports[state_hash]
                return hit
            current = self._report
            if drc:
                h = current.get("body", {}).get("state_hash")
                if h in self._drc_reports:
                    return self._drc_reports[h]
            return current

    def components(self) -> list[JsonDict]:
        self._require_board()
        with self._snap_lock:
            return [dict(c) for c in self._snap_components]

    def facts(self) -> Mapping[str, Any]:
        """Board facts plus ``decap_serves``: which supply pin each decoupling capacitor serves now."""
        self._require_board()
        serves = self._call(self._decap_serves)
        return {**self._facts, "decap_serves": serves} if serves is not None else self._facts

    def _decap_serves(self) -> list[JsonDict] | None:
        from copperlint.rules.builtin.prox_decap import serving

        if self._live is None or self._read is None:
            return None
        placement = self._placement_of(self._live)
        h = self._state_hash(placement)
        if self._serves is not None and self._serves[0] == h:
            return self._serves[1]
        ctx = self._evaluator_now().context("PROX-DECAP")
        if ctx is None:
            return None
        rows = serving(self._static, placement, self._intent_doc, ctx)
        home = self._home_serves(ctx)
        for r in rows:
            h0 = home.get(r["cap_id"])
            if h0 is not None and h0["ic_id"] != r["ic_id"]:
                r["home_ic"] = h0["ic"]
                r["home_pin"] = h0["pin"]
                r["home_distance_mm"] = h0["distance_mm"]
        self._add_netlist_homes(rows)
        self._serves = (h, rows)
        return rows

    def _add_netlist_homes(self, rows: list[JsonDict]) -> None:
        """For a capacitor with no layout home that differs from its serving IC, name the IC its rail or
        schematic sheet decides (``netlist_ic``, ``netlist_source``): it stays right when the board starts
        with the capacitor displaced. Absent when the netlist does not decide."""
        from copperlint.rules.builtin._decap_home import derive_homes

        homes = {
            self._static.footprints[h.cap].key: h
            for h in derive_homes(self._static, self._intent_doc, self._facts, netlist=True)[0]
        }
        for r in rows:
            h = homes.get(r["cap_id"])
            if h is None:
                continue
            ic = self._static.footprints[h.ic]
            r["netlist_ic"] = ic.ref
            r["netlist_source"] = h.source
            if "home_ic" not in r and ic.key != r["ic_id"]:
                r["home_ic"] = ic.ref

    def _home_serves(self, ctx: Any) -> dict[str, JsonDict]:
        """Capacitor id to its row in the assignment of the placement the session was opened with (the
        layout as it was read), the best record of which IC a capacitor was placed for."""
        from copperlint.rules.builtin.prox_decap import serving

        assert self._read is not None
        if self._home is None or self._home[0] is not self._read:
            rows = serving(self._static, self._read.placement, self._intent_doc, ctx)
            self._home = (self._read, {r["cap_id"]: r for r in rows})
        return self._home[1]

    def history(self) -> list[JsonDict]:
        with self._snap_lock:
            return [dict(h) for h in self._history]

    def log(self, after_seq: int, limit: int) -> list[JsonDict]:
        if self._log is None:
            return []
        out: list[JsonDict] = []
        for ev in SessionLog.read(self._log.path):
            if int(ev.get("seq", 0)) > after_seq:
                out.append(ev)
                if len(out) >= limit:
                    break
        return out

    def job(self, job: str) -> JsonDict:
        found = self._jobs.get(job)
        return found.view()

    def selection(self) -> list[str]:
        return list(self._selection)

    def board_svg(
        self, side: str, focus: str | None, width: int, omit: str | None = None, actor: str = "human:ui"
    ) -> str:
        from copperlint.render.report import marks_from_report
        from copperlint.render.svg import RenderOptions, render_svg

        snap = self._snap_static
        if snap is None:
            raise ServiceError("unavailable", "no board geometry in a report-only session")
        report = self._report
        left_out: frozenset[str] = frozenset()
        if omit:  # the parts of a group of the plan, drawn by the placement pane instead
            try:  # a compact read: no geometry, pad lists or finding tiers, only the member keys
                rows = self.get_assembly("hand", omit, None, actor, compact=True, ids=True).get("rows", [])
            except ServiceError as exc:
                raise ServiceError("invalid_arguments", f"omit: {exc}") from exc
            left_out = frozenset(str(r["key"]) for r in rows if r.get("t") == "m" and "key" in r)
        key = (report["body"]["state_hash"], side, focus, width, tuple(sorted(left_out)))
        with self._snap_lock:
            hit = self._svg_cache.get(key)
        if hit is not None:
            return hit
        try:
            svg = render_svg(
                snap[0],
                snap[1],
                snap[2],
                marks_from_report(report),
                RenderOptions(side=side, focus=focus, width_px=width, omit=left_out),
            )
        except ValueError as exc:
            raise ServiceError("unknown_violation", str(exc)) from exc
        with self._snap_lock:
            self._svg_cache[key] = svg
            while len(self._svg_cache) > 16:
                self._svg_cache.popitem(last=False)
        return svg

    def board_meta(self, side: str, shapes: str | None = None) -> JsonDict:
        from copperlint.render import svg as svgmod

        snap = self._snap_static
        if snap is None:
            raise ServiceError("unavailable", "no board geometry in a report-only session")
        static, placement, _routing = snap
        only = None if side == "both" else side
        rows = [
            i
            for i in range(len(static.footprints))
            if only is None or (int(placement.side[i]) == 1) == (only == "bottom")
        ]
        opts = svgmod.RenderOptions(side=side)
        box = svgmod._fit(svgmod._grow(svgmod._default_box(static, placement, rows), opts.margin_nm))  # pyright: ignore[reportPrivateUsage]
        ox, oy = static.origin
        with self._snap_lock:
            comps = {c["id"]: c for c in self._snap_components}
        meta: JsonDict = {
            "frame": {
                "origin_mm": [nm_to_mm(ox), nm_to_mm(oy)],
                "mirror": side == "bottom",
                "view_box": [
                    nm_to_mm(box[0]),
                    nm_to_mm(box[1]),
                    nm_to_mm(box[2] - box[0]),
                    nm_to_mm(box[3] - box[1]),
                ],
            },
            "footprints": [
                {
                    "ref": static.footprints[i].ref,
                    "id": static.footprints[i].key,
                    "side": comps[static.footprints[i].key]["side"],
                    "bbox_mm": comps[static.footprints[i].key]["bbox_mm"],
                    "locked": comps[static.footprints[i].key]["locked"],
                    "pkg": comps[static.footprints[i].key]["pkg"],
                    **(
                        {"value": comps[static.footprints[i].key]["value"]}
                        if "value" in comps[static.footprints[i].key]
                        else {}
                    ),
                }
                for i in rows
                if static.footprints[i].key in comps
            ],
        }
        if shapes == "intent":
            from copperlint.render.intent_shapes import intent_shapes, to_wire

            found = intent_shapes(static, placement, self._lint_intent)
            meta["intent_shapes"] = to_wire(static, found)
        return meta

    def _require_board(self) -> None:
        if self.mode == "report":
            raise ServiceError("read_only", "report sessions hold only a saved report")

    # ================================================================== write guards

    def _check_write(self, actor: str) -> None:
        if self.mode == "report":
            raise ServiceError("read_only", "report sessions are read only")
        if self._closed:
            raise ServiceError("unknown_session", f"session {self.sid} is closed")
        if self._connection in ("disconnected", "reconnecting", "no_board"):
            raise ServiceError(
                "not_connected", "KiCad is not reachable", details={"connection": self._connection}
            )
        if is_agent(actor):
            notice = self._revert_notices.pop(actor, None)
            if notice is not None:
                raise ServiceError(
                    "revert_detected",
                    "the user undid your work in KiCad; re-read the board before continuing",
                    details=notice,
                )
            if self._paused:
                raise ServiceError("paused", "the human paused agent writes")
            if self._escalated:
                raise ServiceError("escalated", "agent writes stopped after repeated non-improving steps")
            self._check_limits(actor)

    # ------------------------------------------------------------------ agent limits and waiting commits

    def _cfg(self, attr: str, default: int = 0) -> int:
        return int(getattr(self._config, attr, default))

    def _check_limits(self, actor: str) -> None:
        now = self._clock() if self._wait_from is None else self._wait_from
        since = self._limit_since.get(actor, now)  # starts at the first write that was applied
        for which, used in (
            ("max_steps", self._limit_steps.get(actor, 0)),
            ("max_wall_s", now - since),
            ("stall_steps", self._limit_stall.get(actor, 0)),
        ):
            value = self._cfg(f"agents_limits_{which}")
            if value > 0 and used >= value:
                self.limit_hit(actor, which, value)
                raise ServiceError(
                    "limit_reached",
                    f"this agent reached the limit {which} ({value}); the person can resume or raise it",
                    details={"which": which, "value": value},
                )

    def limit_hit(self, actor: str, which: str, value: int) -> None:
        def run() -> None:
            hit: JsonDict = {"which": which, "value": value}
            if self._limits_hit.get(actor) == hit:
                return
            self._limits_hit[actor] = hit
            if self._log is not None:
                self._log.append("limit_reached", actor=actor, **hit)
            self._emit(
                "agents", paused=self._paused, escalated=self._escalated, limit={"actor": actor, **hit}
            )
            self._publish_snapshot()

        self._call(run, HUMAN_PRIORITY)

    def _waiting(self) -> Transaction | None:
        """The transaction that waits for the person, if any."""
        tx = self._session.open_transaction if self._session is not None else None
        return tx if tx is not None and tx.state is TxState.PENDING else None

    def _refuse_pending(self, actor: str) -> None:
        if is_agent(actor) and self._pending is not None:
            raise self._pending_error("waiting for the person to accept or reject the commit")

    def _pending_error(self, message: str) -> ServiceError:
        return ServiceError("pending_commit", message, details={"owner": self._tx_owner}, retryable=True)

    def _must_hold(self, tx: Transaction, owner: str) -> bool:
        """Whether this commit of ``owner`` waits for the person. Only commits that moved or locked parts
        do; an automatic transaction that raised HARD is rolled back at once (nothing to approve)."""
        if not self._approve_commits or not is_agent(owner) or tx.state is not TxState.OPEN:
            return False
        if not tx.moved_uuids:
            return False
        if not self._tx_auto:
            return True
        assert self._session is not None
        before = tx.checkpoint.hard or 0
        return self._session.hard_count(self._session.live()) <= before

    def _hold_tx(self, tx: Transaction, owner: str, note: str | None) -> CommitOutcome:
        assert self._session is not None
        outcome = tx.hold_for_approval(note)
        self._wait_from = self._clock()
        live = self._session.known or self._session.live()
        self._history_note = note
        self._update_current(live, source="agent")
        self._history_note = None
        self._pending = {
            "txn": tx.id,
            "owner": owner,
            "moved_refs": self._refs_of(tx.moved_uuids),
            "hard_before": outcome.hard_before,
            "hard_now": outcome.hard_after,
            "score_before": self._tx_score_before,
            "score_now": score_view(self._report["body"]["summary"]),
            "note": note,
            "at": _iso(_utc_now()),
        }
        self._emit(
            "txn", id=tx.id, owner=owner, state="pending",
            hard_before=outcome.hard_before, hard_after=outcome.hard_after,
            **({"note": note} if note else {}),
        )  # fmt: skip
        self._publish_snapshot()
        return outcome

    def approve_commits(self, on: bool) -> JsonDict:
        """The person's switch "I approve agent commits", for this session only."""

        def run() -> JsonDict:
            self._require_board()
            self._approve_commits = bool(on)
            if self._log is not None:
                self._log.append("approve_commits", on=bool(on), actor="human:ui")
            self._publish_snapshot()
            self._emit("agents", paused=self._paused, escalated=self._escalated, approve_commits=bool(on))
            return self._snap_info

        return self._call(run, HUMAN_PRIORITY)

    def _waiting_txn(self, txn: int) -> Transaction:
        self._check_write("human:ui")
        tx = self._waiting()
        if tx is None:
            raise ServiceError("no_transaction", "no commit is waiting")
        if tx.id != txn:
            raise ServiceError("stale_state", "another commit is waiting now", details={"txn": tx.id})
        return tx

    def accept_txn(self, txn: int) -> JsonDict:
        def run() -> JsonDict:
            tx = self._waiting_txn(txn)
            note = None if self._pending is None else self._pending.get("note")
            if self._log is not None:
                self._log.append("txn_accepted", txn=tx.id, actor="human:ui")
            with self._errors(), self._retry_for("human:ui"):
                outcome = self._commit_tx(tx, "human:ui", accept=True, note=note)
            return self._commit_view(tx, outcome)

        out = self._call(run, HUMAN_PRIORITY)
        svc = getattr(self, "_asm_service", None)
        if svc is not None:  # on this thread: the plan is written under the assembly lock
            svc.record_ready()
        return out

    def reject_txn(self, txn: int, reason: str) -> JsonDict:
        def run() -> JsonDict:
            tx = self._waiting_txn(txn)
            owner = self._tx_owner or "cli"
            if self._log is not None:
                self._log.append("txn_rejected", txn=tx.id, actor="human:ui", reason=reason)
            with self._errors(), self._retry_for("human:ui"):
                rb = tx.rollback(reason="person_rejected")
            return self._rolled_back(tx, owner, rb, rejected=True)

        return self._call(run, HUMAN_PRIORITY)

    def _settle(self, txn: int, committed: bool) -> None:
        """A commit that waited was closed: its assembly step is recorded only when it was committed."""
        release, self._pending_release = self._pending_release, ()
        if release and not committed and self._session is not None:
            self._session.session_held.update(release)
        if self._wait_from is not None:  # time waiting for the person is not an agent's wall time
            waited, self._wait_from = self._clock() - self._wait_from, None
            self._limit_since = {a: since + waited for a, since in self._limit_since.items()}
        svc = getattr(self, "_asm_service", None)
        if svc is not None and txn == self._asm_txn:
            self._asm_txn = None
            svc.settle(txn, committed)

    def _rolled_back(
        self, tx: Transaction, owner: str, rb: RollbackOutcome, *, rejected: bool = False
    ) -> JsonDict:
        assert self._session is not None
        self._tx_owner = None
        if self._pending is not None:
            self._pending = None
            self._settle(tx.id, False)
        live = self._session.known or self._session.live()
        self._update_current(live, source="agent" if is_agent(owner) else "human")
        self._account(owner, CommitOutcome(False, 0, 0, rb))
        why: JsonDict = {"reason": "person_rejected"} if rejected else {}
        self._emit("txn", id=tx.id, owner=owner, state="rolled_back", **why)
        self._publish_snapshot()
        return {
            "session": self.sid,
            "txn": {**self._txn_view(tx), "auto": False},
            "rollback": self._rollback_view(rb),
            "state_hash": self._report["body"]["state_hash"],
            "score": score_view(self._report["body"]["summary"]),
        }

    def take_revert_notice(self, actor: str) -> JsonDict | None:
        """The pending revert notice of an agent (consumed), for the MCP layer to report once."""
        return self._call(lambda: self._revert_notices.pop(actor, None), HUMAN_PRIORITY)

    def _txn_for(self, actor: str) -> Transaction | None:
        """The open transaction ``actor`` may step into; raises ``transaction_open`` for someone else's."""
        assert self._session is not None
        tx = self._session.open_transaction
        if tx is None:
            return None
        self._refuse_pending(actor)
        if self._tx_owner != actor:
            raise ServiceError(
                "transaction_open",
                f"a transaction of {self._tx_owner} is open; commit or roll it back first",
                details={"owner": self._tx_owner, "txn": tx.id},
            )
        return tx

    @contextmanager
    def _retry_for(self, actor: str) -> Iterator[None]:
        assert self._bridge is not None
        if is_agent(actor):
            policy = RetryPolicy(max_total=max(0.0, self._opts.busy_wait_s - 5.0))
        else:
            policy = RetryPolicy(initial_delay=0.05, max_total=self._opts.ui_busy_wait_s)
        with self._bridge.using_retry(policy):
            yield

    def _refs_of(self, uuids: Sequence[str]) -> list[str]:
        if self._read is None:
            return list(uuids)
        by = {fp.fp_uuid: fp.ref for fp in self._read.static.footprints}
        return [by.get(u, u) for u in uuids]

    def _uuids_of(self, ids: Sequence[str]) -> list[str]:
        """Component ids (symbol path, ``fp:<uuid>``) or raw footprint uuids to footprint uuids."""
        static = self._static
        out: list[str] = []
        by_uuid = {fp.fp_uuid for fp in static.footprints}
        for cid in ids:
            row = static.index.get(cid)
            if row is not None:
                out.append(static.footprints[row].fp_uuid)
            elif cid.startswith("fp:") and cid[3:] in by_uuid:
                out.append(cid[3:])
            elif cid in by_uuid:
                out.append(cid)
            else:
                raise ServiceError(
                    "unknown_component", f"no component with id {cid!r}", details={"ids": [cid]}
                )
        return out

    # ================================================================== transactions

    def _begin_tx(self, label: str, actor: str, *, auto: bool) -> Transaction:
        assert self._session is not None
        self._refresh_static_if_old()
        tx = self._session.begin(label)
        self._tx_owner = actor
        self._tx_auto = auto
        self._tx_last = self._clock()
        self._tx_interrupted = False
        self._tx_note = None
        self._tx_score_before = score_view(self._report["body"]["summary"])
        self._cp_actor[tx.checkpoint.id] = actor
        self._emit("txn", id=tx.id, owner=actor, state="open", auto=auto)
        return tx

    def _close_failed_auto(self, tx: Transaction) -> None:
        """An automatic transaction whose step failed: close it without touching KiCad when empty."""
        if tx.state is not TxState.OPEN:
            self._tx_owner = None
            return
        if tx.steps == 0:
            tx.abandon("step_failed")
            self._tx_owner = None
            self._emit("txn", id=tx.id, owner=self._tx_owner, state="empty")
        else:
            try:
                self._commit_tx(tx, self._tx_owner or "cli")
            except (BusyTimeout, Disconnected, RevertDetected):
                pass

    def _commit_tx(
        self,
        tx: Transaction,
        actor: str,
        *,
        allow_hard_rise: str | None = None,
        note: str | None = None,
        accept: bool = False,
        force: bool = False,
    ) -> CommitOutcome:
        """Commit through the HARD gate, or hold the commit for the person (``_must_hold``). ``accept``: the
        person said yes to the waiting commit. ``force``: do not hold (the session is closing)."""
        assert self._session is not None
        self._refresh_static_if_old()
        owner = self._tx_owner or actor
        if not accept and not force and self._must_hold(tx, owner):
            return self._hold_tx(tx, owner, note or self._tx_note)
        outcome = tx.commit(allow_hard_rise=allow_hard_rise, accept=accept, note=note)
        self._tx_owner = None
        if self._pending is not None:
            self._pending = None
            self._settle(tx.id, outcome.committed)
        live = self._session.known or self._session.live()
        self._history_note = note
        self._update_current(live, source="human" if not is_agent(owner) else "agent")
        self._history_note = None
        self._account(owner, outcome)
        self._emit(
            "txn",
            id=tx.id,
            owner=owner,
            state="committed" if outcome.committed else "rolled_back",
            hard_before=outcome.hard_before,
            hard_after=outcome.hard_after,
            **({"note": note} if note else {}),
        )
        if accept:
            self._publish_snapshot()
        return outcome

    def _account(self, actor: str, outcome: CommitOutcome) -> None:
        """Escalation counters for agents: non-improving commits and rollbacks in a row."""
        if not is_agent(actor):
            return
        counts = self._esc.setdefault(actor, [0, 0])
        if not outcome.committed:
            counts[1] += 1
        else:
            counts[1] = 0
            before = self._tx_score_before
            after = score_view(self._report["body"]["summary"])
            if before is not None and score_key(after) < score_key(before):
                counts[0] = 0
            else:
                counts[0] += 1
        most = self._cfg("mcp_escalate_non_improving", self._opts.escalate_non_improving)
        backs = self._cfg("mcp_escalate_rollbacks", self._opts.escalate_rollbacks)
        if (most > 0 and counts[0] >= most) or (backs > 0 and counts[1] >= backs):
            self._escalated = True
            if self._log is not None:
                self._log.append("escalated", actor=actor, non_improving=counts[0], rollbacks=counts[1])
            self._emit(
                "agents",
                paused=self._paused,
                escalated=True,
                reason="non_improving" if counts[0] else "rollbacks",
            )
            self._publish_snapshot()

    def _run_step(
        self, step: Step, actor: str, label: str, *, release: Sequence[str] = (), note: str | None = None
    ) -> tuple[StepResult, Transaction, CommitOutcome | None]:
        """One step in the actor's open transaction, else in an automatic one (committed with the gate)."""
        assert self._session is not None
        tx = self._txn_for(actor)
        auto = tx is None
        if tx is not None and is_agent(actor) and tx.steps >= self._opts.max_steps_per_txn:
            raise ServiceError("budget_exhausted", f"{tx.steps} steps in this transaction; commit first")
        if is_agent(actor) and self._actor_steps.get(actor, 0) >= self._opts.max_steps_per_actor:
            raise ServiceError("budget_exhausted", "the step budget of this agent session is spent")
        if tx is None:
            with self._errors(), self._retry_for(actor):
                tx = self._begin_tx(label, actor, auto=True)
        n_cp = len(self._session.checkpoints)
        hard_was = score_view(self._report["body"]["summary"])["hard"]
        try:
            with self._errors(), self._retry_for(actor):
                result = tx.step(step, release=release, note=note)
        except BaseException:
            if auto:
                self._close_failed_auto(tx)
            raise
        for cp in self._session.checkpoints[n_cp:]:
            self._cp_actor[cp.id] = actor
        self._tx_last = self._clock()
        if result.committed:
            self._actor_steps[actor] = self._actor_steps.get(actor, 0) + 1
        live = self._session.known or self._session.live()
        self._tx_note = note or self._tx_note
        self._history_note = note
        self._update_current(live, source="agent" if is_agent(actor) else "human")
        self._history_note = None
        if result.committed and is_agent(actor):
            self._limit_since.setdefault(actor, self._clock())
            self._limit_steps[actor] = self._limit_steps.get(actor, 0) + 1
            if result.moved:
                lower = score_view(self._report["body"]["summary"])["hard"] < hard_was
                self._limit_stall[actor] = 0 if lower else self._limit_stall.get(actor, 0) + 1
        self._emit(
            "step",
            txn=tx.id,
            actor=actor,
            moved_refs=self._refs_of(result.moved),
            message=step.message,
            score=score_view(self._report["body"]["summary"]),
            **({"note": note} if note else {}),
        )
        outcome = None
        if auto:
            with self._errors():
                outcome = self._commit_tx(tx, actor)
        return result, tx, outcome

    def _txn_view(self, tx: Transaction, outcome: CommitOutcome | None = None) -> JsonDict:
        out: JsonDict = {
            "id": tx.id,
            "state": tx.state.value if tx.state is not TxState.EMPTY else "committed",
            "steps": tx.steps,
            "auto": self._tx_auto if self._tx_owner is not None else bool(outcome is not None),
        }
        if outcome is not None:
            out["hard_before"] = outcome.hard_before
            out["hard_after"] = outcome.hard_after
        return out

    def _rollback_view(self, rb: RollbackOutcome | None) -> JsonDict | None:
        if rb is None:
            return None
        return {
            "restored_refs": self._refs_of(rb.restored),
            "conflict_refs": self._refs_of(rb.conflicts),
            "removed": len(rb.removed),
            "recreated": len(rb.recreated),
            "exact": rb.exact,
        }

    def _commit_view(self, tx: Transaction, outcome: CommitOutcome) -> JsonDict:
        waits: JsonDict = {"pending": True, "hard_now": outcome.hard_after} if outcome.pending else {}
        return {
            **waits,
            "session": self.sid,
            "txn": {**self._txn_view(tx, outcome), "auto": False},
            "committed": outcome.committed,
            "hard_before": outcome.hard_before,
            "hard_after": outcome.hard_after,
            "rollback": self._rollback_view(outcome.rollback),
            "state_hash": self._report["body"]["state_hash"],
            "score": score_view(self._report["body"]["summary"]),
        }

    # ------------------------------------------------------------------ public transaction API

    def begin(self, label: str | None, actor: str) -> JsonDict:
        def run() -> JsonDict:
            self._check_write(actor)
            self._refuse_pending(actor)
            assert self._session is not None
            if self._session.open_transaction is not None:
                raise ServiceError(
                    "transaction_open", "a transaction is already open", details={"owner": self._tx_owner}
                )
            with self._errors():
                self._ensure_fresh()
                tx = self._begin_tx(label or "", actor, auto=False)
            self._publish_snapshot()
            return {
                "session": self.sid,
                "txn": self._txn_view(tx),
                "checkpoint": tx.checkpoint.id,
                "state_hash": self._report["body"]["state_hash"],
                "score": score_view(self._report["body"]["summary"]),
            }

        return self._call(run, _priority(actor))

    def _open_for(self, actor: str) -> Transaction:
        assert self._session is not None
        if is_agent(actor):
            notice = self._revert_notices.pop(actor, None)
            if notice is not None:
                raise ServiceError("revert_detected", "the user undid your work in KiCad", details=notice)
        tx = self._session.open_transaction
        if tx is None:
            raise ServiceError("no_transaction", "no transaction is open")
        if self._tx_owner != actor and is_agent(actor):
            raise ServiceError(
                "transaction_open",
                "the open transaction belongs to someone else",
                details={"owner": self._tx_owner},
            )
        return tx

    def commit(self, actor: str, note: str | None = None) -> JsonDict:
        def run() -> JsonDict:
            if self.mode == "report":
                raise ServiceError("read_only", "report sessions are read only")
            tx = self._open_for(actor)
            if tx.state is TxState.PENDING:
                raise self._pending_error("this commit already waits for the person")
            with self._errors(), self._retry_for(actor):
                outcome = self._commit_tx(tx, actor, note=note)
            return self._commit_view(tx, outcome)

        return self._call(run, _priority(actor))

    def rollback(self, actor: str) -> JsonDict:
        def run() -> JsonDict:
            if self.mode == "report":
                raise ServiceError("read_only", "report sessions are read only")
            tx = self._open_for(actor)
            if tx.state is TxState.PENDING and not is_agent(actor):
                raise self._pending_error("accept or reject the waiting commit instead")
            owner = self._tx_owner or actor
            with self._errors(), self._retry_for(actor):
                rb = tx.rollback(reason="requested")
            return self._rolled_back(tx, owner, rb)

        return self._call(run, _priority(actor))

    def revert_to(self, checkpoint: int, actor: str) -> JsonDict:
        def run() -> JsonDict:
            self._check_write(actor)
            self._refuse_pending(actor)
            assert self._session is not None
            if self._session.open_transaction is not None:
                raise ServiceError(
                    "transaction_open",
                    "commit or roll back the open transaction first",
                    details={"owner": self._tx_owner},
                )
            with self._errors(), self._retry_for(actor):
                self._ensure_fresh()
                self._session.checkpoint(checkpoint)
                self._tx_score_before = score_view(self._report["body"]["summary"])

                def hold(tx: Transaction) -> CommitOutcome:
                    self._tx_owner, self._tx_auto, self._tx_note = actor, True, None
                    return self._commit_tx(tx, actor)

                finish = hold if self._approve_commits and is_agent(actor) else None
                result = self._session.revert_to(checkpoint, finish=finish)
            live = self._session.known or self._session.live()
            self._update_current(live, source="human" if not is_agent(actor) else "agent")
            tx_view = {
                "id": result.txn,
                "state": _txn_state(result.commit),
                "steps": 1 if result.restored else 0,
                "auto": True,
                "hard_before": result.commit.hard_before,
                "hard_after": result.commit.hard_after,
            }
            self._emit("txn", id=result.txn, owner=actor, state=tx_view["state"])
            rb = self._rollback_view(result.commit.rollback)
            if rb is None:
                rb = {
                    "restored_refs": self._refs_of(result.restored),
                    "conflict_refs": self._refs_of(result.conflicts),
                    "removed": 0,
                    "recreated": 0,
                    "exact": not result.conflicts,
                }
            return {
                "session": self.sid,
                "txn": tx_view,
                "committed": result.commit.committed,
                **({"pending": True, "hard_now": result.commit.hard_after} if result.commit.pending else {}),
                "hard_before": result.commit.hard_before,
                "hard_after": result.commit.hard_after,
                "rollback": rb,
                "state_hash": self._report["body"]["state_hash"],
                "score": score_view(self._report["body"]["summary"]),
            }

        return self._call(run, _priority(actor))

    # ================================================================== actions

    def _ensure_fresh(self) -> None:
        """Poll the board now so a command acts on the latest state (user edits become holds first)."""
        assert self._session is not None and self._bridge is not None
        try:
            with self._bridge.using_retry(NO_RETRY):
                live = self._session.live()
        except BusyTimeout:
            return  # the write will meet the busy KiCad itself
        if self._live is None or live.hash != self._live.hash:
            self._on_board_changed(live)

    def _prepare(
        self,
        actions: Sequence[Mapping[str, Any]],
        expected: str | None,
        auto_legalise: bool,
        *,
        fresh: bool,
        preview: bool = False,
        fixed: Collection[str] = (),
        release_keys: Collection[str] = (),
    ) -> _Prep:
        self._require_board()
        if not actions:
            raise ServiceError("invalid_arguments", "actions must hold at least one action")
        if fresh:
            with self._errors():
                self._ensure_fresh()
        before = self._report
        current = before["body"]["state_hash"]
        if expected is not None and expected != current:
            raise ServiceError(
                "stale_state", "the board changed since that state", details={"current_state_hash": current}
            )
        assert self._session is not None
        held_uuids = self._session.held()
        held_keys = {fp.key for fp in self._static.footprints if fp.fp_uuid in held_uuids} - set(release_keys)
        ev = self._evaluator_now().fork()
        agent_keys = {fp.key for fp in self._static.footprints if fp.fp_uuid in self._agent_locks}
        res = resolve_actions(
            ev,
            [dict(a) for a in actions],
            held=held_keys,
            auto_legalise=auto_legalise,
            agent_held=agent_keys & held_keys,
            preview=preview,
            fixed=fixed,
        )
        final = res.final
        locks = res.locks()
        if locks:
            locked = final.locked.copy()
            for row in locks:
                locked[row] = True
            final = Placement(
                x=final.x, y=final.y, rot=final.rot, side=final.side, locked=locked, outline=final.outline
            )
        after = self._lint(final)
        return _Prep(res, before, after, final, locks)

    def _preview_view(self, prep: _Prep) -> JsonDict:
        static = self._static
        ox, oy = static.origin
        res = prep.resolution
        auto_rows = set(res.auto_legalised) | set(res.auto_legalise_failed)
        last_by_row: dict[int, int] = {}
        for r in res.results:
            for m in r.moves:
                last_by_row[m.row] = r.index
        resolved: list[JsonDict] = []
        for r in res.results:
            moves = [
                {
                    "ref": static.footprints[m.row].ref,
                    "from": pose_view(m.before[0] + ox, m.before[1] + oy, m.before[2]),
                    "to": pose_view(m.after[0] + ox, m.after[1] + oy, m.after[2]),
                }
                for m in r.moves
            ]
            legalised, failed = r.legalised, r.legalise_failed
            for row in sorted(auto_rows):
                if last_by_row.get(row) == r.index:
                    if row in res.auto_legalised:
                        legalised = True
                        fx, fy, frot = (
                            int(prep.final.x[row]),
                            int(prep.final.y[row]),
                            int(prep.final.rot[row]),
                        )
                        after = [m for m in r.moves if m.row == row][-1].after
                        moves.append(
                            {
                                "ref": static.footprints[row].ref,
                                "from": pose_view(after[0] + ox, after[1] + oy, after[2]),
                                "to": pose_view(fx + ox, fy + oy, frot),
                            }
                        )
                    else:
                        failed = True
            err = None if r.error is None else {"code": r.error.code, "message": r.error.message}
            resolved.append(
                {
                    "index": r.index,
                    "tool": r.tool,
                    "moves": moves,
                    "legalised": legalised,
                    "legalise_failed": failed,
                    "error": err,
                }
            )
            if r.pattern is not None:
                resolved[-1]["pattern"] = dict(r.pattern)
        refused = res.refused
        failed_rows = res.legalise_failed_rows()
        failed_refs = [static.footprints[r].ref for r in failed_rows]
        sb = score_view(prep.before["body"]["summary"])
        sa = score_view(prep.after["body"]["summary"])
        out: JsonDict = {
            "session": self.sid,
            "state_hash_before": prep.before["body"]["state_hash"],
            "state_hash_after": prep.after["body"]["state_hash"],
            "resolved": resolved,
            "refused": None if refused is None else {"code": refused.code, "refs": list(refused.refs)},
            "score_before": sb,
            "score_after": sa,
            "delta": delta_view(sb, sa),
            "improves": score_key(sa) < score_key(sb),
            "would_raise_hard": sa["hard"] > sb["hard"],
            "legalise_failed": bool(failed_rows),
            "legalise_failed_refs": failed_refs,
            "violations": violation_diff(prep.before["body"]["violations"], prep.after["body"]["violations"]),
        }
        stale = self._stale_routing(prep.final, prep.after["body"]["violations"])
        if stale is not None:
            ids = set(stale["ids"])
            out["stale_routing"] = {
                "count": stale["count"],
                "cost": stale["cost"],
                "refs": stale["refs"],
                "soft_cost_without": round(float(sa["soft_cost"]) - stale["cost"], 6),
            }
            for v in out["violations"]["new"]:
                if v["id"] in ids:
                    v["stale_routing"] = True
        return out

    def preview(
        self,
        actions: Sequence[Mapping[str, Any]],
        expected_state_hash: str | None,
        auto_legalise: bool = True,
        actor: str | None = None,
    ) -> JsonDict:
        def run() -> JsonDict:
            if self.mode == "report":
                raise ServiceError("read_only", "report sessions are read only")
            prep = self._prepare(
                actions, expected_state_hash, auto_legalise, fresh=False, preview=True,
                fixed=self._hand_fixed_for(actor),
            )  # fmt: skip
            return self._preview_view(prep)

        return self._call(run, AGENT_PRIORITY)

    def _hand_fixed_for(self, actor: str | None) -> frozenset[str]:
        """Keys of the parts of groups a person places, for an agent (``hand_group``); none for a person."""
        if actor is None or not is_agent(actor):
            return frozenset()
        return self._assembly().hand_fixed_keys()  # fails closed: an unreadable plan refuses the agent

    def _markers(
        self,
        report: Mapping[str, Any],
        *,
        tiers: Sequence[str] | None = None,
        rules: Sequence[str] | None = None,
        top: int | None = None,
    ) -> tuple[OverlayCircle, ...]:
        out: list[OverlayCircle] = []
        limit = self._opts.overlays_top if top is None else top
        for v in report["body"]["violations"]:
            if tiers and v["tier"] not in tiers:
                continue
            if rules and v["rule"] not in rules:
                continue
            at = v.get("at_mm")
            if not at:
                continue
            out.append(
                OverlayCircle(
                    (mm_to_nm(at[0]), mm_to_nm(at[1])),
                    MARKER_RADIUS_NM.get(str(v["tier"]), MARKER_RADIUS_NM["SOFT"]),
                    MARKER_WIDTH_NM,
                )
            )
            if len(out) >= limit:
                break
        return tuple(out)

    def _overlay_ids(self) -> tuple[str, ...]:
        assert self._bridge is not None
        return tuple(
            c.uuid
            for c in self._bridge.created_items()
            if c.kind == "overlay" and c.uuid not in self._asm_overlays
        )

    def apply(
        self,
        actions: Sequence[Mapping[str, Any]],
        message: str | None,
        expected_state_hash: str | None,
        auto_legalise: bool,
        actor: str,
        allow_hard_increase: bool = False,
        note: str | None = None,
    ) -> JsonDict:
        def run() -> JsonDict:
            self._check_write(actor)
            return self._apply(
                actions, message, expected_state_hash, auto_legalise, actor, allow_hard_increase, note
            )

        return self._human_or_agent(
            run,
            actor,
            lambda: self._apply(actions, message, None, auto_legalise, actor, allow_hard_increase, note),
        )

    def _apply(
        self,
        actions: Sequence[Mapping[str, Any]],
        message: str | None,
        expected: str | None,
        auto_legalise: bool,
        actor: str,
        allow_hard_increase: bool = False,
        note: str | None = None,
        hand: frozenset[str] | None = None,
    ) -> JsonDict:
        """``hand``: the keys of the held members of a hand group a person moves (their holds stay, the step
        may still move them); the HARD gate then also holds for a person (``would_raise_hard``)."""
        assert self._session is not None and self._bridge is not None
        self._txn_for(actor)  # fail early on someone else's transaction
        prep = self._prepare(
            actions, expected, auto_legalise, fresh=True,
            fixed=self._hand_fixed_for(actor), release_keys=hand or (),
        )  # fmt: skip
        view = self._preview_view(prep)
        failed = [r for r in prep.resolution.results if r.error is not None]
        if failed:
            first = failed[0].error
            assert first is not None
            raise ServiceError(
                first.code,
                first.message,
                details={
                    "refs": list(first.refs),
                    "per_action": [
                        {
                            "index": r.index,
                            "code": r.error.code,
                            "message": r.error.message,
                            "refs": list(r.error.refs),
                        }
                        for r in failed
                        if r.error is not None
                    ],
                },
            )
        if (is_agent(actor) or hand is not None) and not allow_hard_increase and view["would_raise_hard"]:
            raise ServiceError(
                "would_raise_hard",
                f"these actions would raise the HARD count from {view['score_before']['hard']} to "
                f"{view['score_after']['hard']}; nothing was applied",
                details={
                    "hard_before": view["score_before"]["hard"],
                    "hard_after": view["score_after"]["hard"],
                    "new_hard": [
                        {"id": v["id"], "rule": v["rule"], "refs": v["refs"]}
                        for v in view["violations"]["new"]
                        if v["tier"] == "HARD"
                    ],
                },
                hint="apply_actions dry_run shows the new violations; fix the poses, or pass "
                "allow_hard_increase",
            )
        static = self._static
        ox, oy = static.origin
        start = prep.resolution.start
        moved = prep.resolution.moved_rows()
        locks = set(prep.locks)
        live_locks = locks if self.mode == "live" else set()
        transforms: list[FootprintTransform] = []
        for row in sorted(set(moved) | live_locks):
            fp = static.footprints[row]
            f = prep.final
            if row in moved:
                transforms.append(
                    FootprintTransform(
                        fp.fp_uuid,
                        x=int(f.x[row]) + ox,
                        y=int(f.y[row]) + oy,
                        rot=int(f.rot[row]),
                        lock=True if row in live_locks else None,
                    )
                )
            else:
                transforms.append(FootprintTransform(fp.fp_uuid, lock=True))
        if self.mode == "offline" and locks:
            self._hold_rows(sorted(locks), actor)
        create: tuple[OverlayCircle, ...] = ()
        delete: tuple[str, ...] = ()
        refresh = (
            self._overlay_shown
            and self._opts.auto_refresh_overlays
            and self._bridge.overlay_layer is not None
        )
        if refresh and transforms:
            create = self._markers(prep.after)
            delete = self._overlay_ids()
        refs = [static.footprints[r].ref for r in sorted(set(moved) | locks)]
        default = f"{actions[0].get('tool', 'apply')} {', '.join(refs)}" if refs else "apply"
        text = f"copperlint: {message or default}"[:80]
        step = Step(transforms=tuple(transforms), create=create, delete=delete, message=text)
        release = [static.footprints[r].fp_uuid for r in sorted(live_locks)] if not is_agent(actor) else []
        if hand is not None:
            release = [
                static.footprints[r].fp_uuid for r in sorted(moved) if static.footprints[r].key in hand
            ]
        if step.is_empty():
            tx = self._session.open_transaction
            return self._applied_view(
                view,
                prep,
                applied=False,
                txn_state="open" if tx is not None else "none",
                txn=self._txn_view(tx) if tx is not None else None,
                checkpoint=self._session.checkpoints[-1].id if self._session.checkpoints else 0,
                moved=[],
                unchanged=refs,
                overlays=(False, len(self._overlay_ids())),
            )
        result, tx, outcome = self._run_step(step, actor, text, release=release, note=note)
        self._adopt_evaluator(prep.resolution.evaluator)
        if create:
            self._overlay_state = prep.after["body"]["state_hash"]
        txn = self._txn_view(tx, outcome)
        txn["auto"] = outcome is not None
        del start
        out = self._applied_view(
            view,
            prep,
            applied=outcome is None or outcome.committed or outcome.pending,
            txn_state=_txn_state(outcome),
            txn=txn,
            checkpoint=self._session.checkpoints[-1].id,
            moved=self._refs_of(result.moved),
            unchanged=self._refs_of(result.unchanged),
            overlays=(bool(create), len(self._overlay_ids())),
        )
        if outcome is not None and outcome.rollback:
            out["rollback"] = self._rollback_view(outcome.rollback)
        if hand is not None and out["applied"] and moved:
            uuids = [static.footprints[r].fp_uuid for r in sorted(moved)]
            self._session.session_held.update(uuids)
            self._held_on_purpose.update(uuids)
            assert self._log is not None
            self._log.append("hand_held", ids=uuids, actor=actor)
            out["held"] = self._refs_of(uuids)
        return out

    def _applied_view(
        self,
        view: JsonDict,
        prep: _Prep,
        *,
        applied: bool,
        txn_state: str,
        txn: JsonDict | None,
        checkpoint: int,
        moved: list[str],
        unchanged: list[str],
        overlays: tuple[bool, int],
    ) -> JsonDict:
        """The result of an apply. ``state_hash_after`` and ``score_after`` describe the board now (after
        a gated rollback: the restored board); the preview's numbers move to ``predicted``."""
        now = self._report["body"]
        score_now = score_view(now["summary"])
        predicted = {"state_hash": view["state_hash_after"], "score": view["score_after"]}
        out: JsonDict = {
            **view,
            "state_hash_after": now["state_hash"],
            "score_after": score_now,
            "delta": delta_view(view["score_before"], score_now),
            "improves": score_key(score_now) < score_key(view["score_before"]),
            "applied": applied,
            "txn_state": txn_state,
            "committed": txn_state == "committed",  # kept for the window; agents read txn_state
            "predicted": predicted,
            "prediction_matched": now["state_hash"] == predicted["state_hash"],
            "step": {"moved_refs": moved, "unchanged_refs": unchanged},
            "txn": txn,
            "checkpoint": checkpoint,
            "overlays": {"refreshed": overlays[0], "count": overlays[1]},
        }
        if txn_state == "none" or not applied:
            out["violations"] = violation_diff(prep.before["body"]["violations"], now["violations"])
        return out

    def _hold_rows(self, rows: Sequence[int], actor: str) -> None:
        assert self._session is not None and self._log is not None
        uuids = [self._static.footprints[r].fp_uuid for r in rows]
        self._session.session_held.update(uuids)
        self._held_on_purpose.update(uuids)
        if is_agent(actor):
            self._agent_locks.update(uuids)
        self._log.append("hold", ids=uuids, actor=actor)

    # ------------------------------------------------------------------ busy queue for human commands

    def _human_or_agent(
        self, run: Callable[[], JsonDict], actor: str, retry: Callable[[], JsonDict]
    ) -> JsonDict:
        """Agents get ``kicad_busy`` after their wait; human commands meeting a busy KiCad are queued."""
        if is_agent(actor):
            return self._call(run, AGENT_PRIORITY)

        def human() -> JsonDict:
            try:
                return run()
            except ServiceError as exc:
                if exc.code != "kicad_busy":
                    raise
                n = next(self._queued_seq)
                now = self._clock()
                self._queued[n] = _Queued(
                    n, retry, now + self._opts.queue_busy_s, now + self._opts.queue_retry_s
                )
                if self._log is not None:
                    self._log.append("command_queued", command=n, actor=actor)
                self._publish_snapshot()
                return {"queued": True, "command": n}

        return self._call(human, HUMAN_PRIORITY)

    def _retry_queued(self, now: float) -> None:
        assert self._bridge is not None
        for n, q in list(self._queued.items()):
            if now < q.next_try:
                continue
            if now > q.deadline:
                del self._queued[n]
                self._emit(
                    "command",
                    n=n,
                    status="failed",
                    error={"code": "kicad_busy", "message": "KiCad stayed busy"},
                )
                continue
            try:
                self._bridge.connection_state()
                with self._bridge.using_retry(NO_RETRY):
                    self._bridge.placements()
            except (KiCadBusy, BusyTimeout, Disconnected):
                q.next_try = now + self._opts.queue_retry_s
                continue
            del self._queued[n]
            try:
                q.fn()
            except ServiceError as exc:
                if exc.code == "kicad_busy":
                    self._queued[n] = q
                    q.next_try = now + self._opts.queue_retry_s
                    continue
                self._emit("command", n=n, status="failed", error={"code": exc.code, "message": exc.message})
            except Exception as exc:  # noqa: BLE001
                self._emit("command", n=n, status="failed", error={"code": "internal", "message": str(exc)})
            else:
                self._emit("command", n=n, status="done")
            if self._log is not None:
                self._log.append("command_done", command=n)
        self._publish_snapshot()

    def cancel_command(self, n: int) -> JsonDict:
        def run() -> JsonDict:
            if self._queued.pop(n, None) is None:
                raise ServiceError("invalid_arguments", f"no queued command {n}", http_status=404)
            self._emit("command", n=n, status="cancelled")
            self._publish_snapshot()
            return {"ok": True}

        return self._call(run, HUMAN_PRIORITY)

    # ================================================================== overlays, lock, holds, selection

    def set_overlay_layer(self, layer: str) -> JsonDict:
        def run() -> JsonDict:
            self._require_board()
            assert self._bridge is not None
            with self._errors():
                self._bridge.set_overlay_layer(layer)
            if self._log is not None:
                self._log.append("overlay_layer", layer=layer)
            self._publish_snapshot()
            self._emit("overlays", **self._overlay_view())
            return self._snap_info

        return self._call(run, HUMAN_PRIORITY)

    def render_overlays(self, spec: Mapping[str, Any], actor: str) -> JsonDict:
        def run() -> JsonDict:
            self._check_write(actor)
            assert self._bridge is not None
            default_note: str | None = None
            if self._bridge.overlay_layer is None:
                with self._errors():
                    self._refresh_overlay_layers()  # the user may have enabled a layer since the attach
                suggestion = self.suggested_overlay_layer()
                if suggestion is None or is_agent(actor):
                    raise ServiceError(
                        "overlay_layer_not_set",
                        "no overlay layer chosen",
                        hint=(
                            "ask the human to pick an overlay layer in the copperlint window "
                            f"(suggested: {suggestion})"
                            if suggestion
                            else "ask the human to enable a user layer such as User.1 in KiCad "
                            "(File > Board Setup > Board Editor Layers) and pick it in the copperlint window"
                        ),
                    )
                with self._errors():
                    self._bridge.set_overlay_layer(suggestion)
                if self._log is not None:
                    self._log.append("overlay_layer", layer=suggestion, chosen="default")
                default_note = (
                    f"No overlay layer was chosen, so {suggestion} was used (the first enabled user layer). "
                    "Change it in Controls > Overlays."
                )
            with self._errors():
                self._ensure_fresh()
            markers = self._markers(
                self._report, tiers=spec.get("tiers"), rules=spec.get("rules"), top=spec.get("top")
            )
            old = self._overlay_ids()
            result, _tx, _outcome = self._run_step(
                Step(create=markers, delete=old, message="copperlint: overlays"), actor, "overlays"
            )
            self._overlay_shown = True
            self._overlay_state = self._report["body"]["state_hash"]
            self._publish_snapshot()
            self._emit("overlays", **self._overlay_view())
            out: JsonDict = {
                "session": self.sid,
                "layer": self._bridge.overlay_layer,
                "created": len(result.created),
                "deleted": len(result.deleted),
                "state_hash": self._report["body"]["state_hash"],
            }
            if default_note is not None:
                out["layer_default"] = True
                out["note"] = default_note
            return out

        return self._human_or_agent(run, actor, run)

    def clear_overlays(self, actor: str) -> JsonDict:
        def run() -> JsonDict:
            self._check_write(actor)
            assert self._bridge is not None
            ids = tuple(c.uuid for c in self._bridge.created_items())
            result, _tx, _outcome = self._run_step(
                Step(delete=ids, message="copperlint: clear overlays"), actor, "clear overlays"
            )
            self._overlay_shown = False
            self._overlay_state = None
            self._publish_snapshot()
            self._emit("overlays", **self._overlay_view())
            return {"session": self.sid, "deleted": len(result.deleted), "missing": len(result.missing)}

        return self._human_or_agent(run, actor, run)

    def lock(self, ids: Sequence[str], actor: str) -> JsonDict:
        def run() -> JsonDict:
            self._check_write(actor)
            self._require_board()
            uuids = self._uuids_of(ids)
            if self.mode == "offline":
                rows = [i for i, fp in enumerate(self._static.footprints) if fp.fp_uuid in set(uuids)]
                self._hold_rows(rows, actor)
                self._publish_snapshot()
                return {"session": self.sid, "locked_refs": [], "held_refs": self._refs_of(uuids)}
            step = Step(
                transforms=tuple(FootprintTransform(u, lock=True) for u in uuids), message="copperlint: lock"
            )
            release = uuids if not is_agent(actor) else []
            result, _tx, _outcome = self._run_step(step, actor, "lock", release=release)
            return {"session": self.sid, "locked_refs": self._refs_of(result.moved), "held_refs": []}

        return self._human_or_agent(run, actor, run)

    def held_parts(self) -> JsonDict:
        """The parts copperlint holds now (a person moved them in KiCad or held them; never a KiCad lock), as
        ``{id, ref}`` rows by reference: what the window asks about before a fresh start, so the person
        chooses which holds to give up. ``pending`` counts the parts of a bulk change nobody decided yet."""

        def run() -> JsonDict:
            self._require_board()
            assert self._session is not None
            held = frozenset(self._session.session_held)
            rows = [{"id": fp.key, "ref": fp.ref} for fp in self._static.footprints if fp.fp_uuid in held]
            rows.sort(key=lambda r: (natural_key(r["ref"]), r["id"]))
            pending = self._session.pending_bulk
            return {"session": self.sid, "parts": rows, "pending": len(pending.uuids) if pending else 0}

        return self._call(run, HUMAN_PRIORITY)

    def release_hold(self, ids: Sequence[str]) -> JsonDict:
        def run() -> JsonDict:
            self._require_board()
            assert self._session is not None and self._log is not None
            uuids = self._uuids_of(ids)
            released = [u for u in uuids if u in self._session.session_held]
            self._session.session_held.difference_update(released)
            self._agent_locks.difference_update(released)
            self._held_on_purpose.difference_update(released)
            self._log.append("hold_released", ids=released)
            self._publish_snapshot()
            return {"released": self._refs_of(released)}

        return self._call(run, HUMAN_PRIORITY)

    def decide_bulk_change(self, decision: str) -> JsonDict:
        """Settle the pending bulk change: ``hold`` its parts or ``leave`` them movable. Person only."""
        if decision not in ("hold", "leave"):
            raise ServiceError("invalid_arguments", "decision must be 'hold' or 'leave'")

        def run() -> JsonDict:
            self._require_board()
            assert self._session is not None
            if self._session.pending_bulk is None:
                raise ServiceError("no_pending_bulk_change", "there is no pending bulk change to decide")
            count = len(self._session.pending_bulk.uuids)
            self._session.decide_bulk(decision == "hold")
            self._publish_snapshot()
            return {"decision": decision, "count": count}

        return self._call(run, HUMAN_PRIORITY)

    def release_all_holds(self) -> JsonDict:
        """Release every session hold (never a KiCad unlock). Person only."""

        def run() -> JsonDict:
            self._require_board()
            assert self._session is not None
            released = self._session.release_all()
            self._agent_locks.clear()
            self._held_on_purpose.clear()
            self._publish_snapshot()
            return {"released": self._refs_of(released)}

        return self._call(run, HUMAN_PRIORITY)

    def kicad_selection(self) -> JsonDict:
        """The parts selected in KiCad now, read on request (the poll only runs while a window shows)."""

        def run() -> JsonDict:
            if self.mode != "live":
                raise ServiceError("unavailable", "the KiCad selection needs a live KiCad session")
            assert self._bridge is not None
            with self._errors():
                selected = self._bridge.selection()
            self._refresh_schematic()
            keys = {fp.fp_uuid: fp.key for fp in self._static.footprints}
            return {
                "ids": [keys[u] for u in selected if u in keys],
                "at": _iso(_utc_now()),
                "schematic_open": self._schematic_open,
            }

        return self._call(run)

    def select(
        self,
        ids: Sequence[str],
        refs: Sequence[str],
        violation_id: str | None,
        zoom: bool,
        cluster: str | None = None,
        sheet: str | None = None,
    ) -> JsonDict:
        def run() -> JsonDict:
            if self.mode != "live":
                raise ServiceError("unavailable", "selection needs a live KiCad session")
            assert self._bridge is not None
            static = self._static
            if sheet is not None and not (ids or refs or violation_id or cluster):
                raise ServiceError("invalid_arguments", "sheet only narrows ids, refs or a cluster")
            uuids = self._uuids_of(ids) if ids else []
            if cluster is not None:
                doc = self._assembly_doc_or_none()
                uuids += self._uuids_of(kicad_link.cluster_ids(doc, static, cluster))
            for ref in refs:
                rows = [i for i, fp in enumerate(static.footprints) if fp.ref == ref]
                if not rows:
                    raise ServiceError("unknown_component", f"no component {ref!r}", details={"refs": [ref]})
                if len(rows) > 1:
                    raise ServiceError(
                        "ambiguous_ref",
                        f"{ref!r} is ambiguous",
                        details={"ids": [static.footprints[r].key for r in rows]},
                    )
                uuids.append(static.footprints[rows[0]].fp_uuid)
            if violation_id is not None:
                hit = [v for v in self._report["body"]["violations"] if v["id"] == violation_id]
                if not hit:
                    raise ServiceError("unknown_violation", f"{violation_id} is not in the current report")
                uuids += self._uuids_of([i for i in hit[0].get("ids", []) if i in static.index])
            uuids = list(dict.fromkeys(uuids))
            if sheet is not None:
                uuids = kicad_link.on_sheet(static, uuids, sheet)
                if not uuids:
                    raise ServiceError("invalid_arguments", f"none of the parts is on sheet {sheet!r}")
            with self._errors():
                self._bridge.select(uuids)
                zoomed = bool(zoom and uuids and self._bridge.zoom_selection())
            self._select_echo = (tuple(sorted(uuids)), self._clock())
            keys = {fp.fp_uuid: fp.key for fp in static.footprints}
            out: JsonDict = {
                "session": self.sid,
                "selected": [keys.get(u, u) for u in uuids],
                "selected_refs": self._refs_of(uuids),
                "zoomed": zoomed,
            }
            sheets = kicad_link.sheet_counts(static, uuids)
            if len(sheets) > 1:
                out["sheets"] = sheets
            return out

        return self._call(run, HUMAN_PRIORITY)

    @property
    def _ui_visible(self) -> bool:
        now = self._clock()
        for k in [k for k, t in self._visible_windows.items() if now - t > WINDOW_TTL_S]:
            del self._visible_windows[k]
        return bool(self._visible_windows)

    def set_ui_visible(self, visible: bool, window: str | None = None) -> None:
        """One window shows or hides; the session counts as watched while any window is visible."""
        key = window or ""
        if visible:
            fresh = key not in self._visible_windows
            self._visible_windows[key] = self._clock()
            if not fresh:
                return  # a ping of a window already shown
            self._active_until = self._clock() + 300.0
            self._next_copper = 0.0  # a window that was hidden may have missed edits: look now
            self._next_schematic = 0.0
        else:
            self._visible_windows.pop(key, None)

    def mark_activity(self) -> None:
        """An MCP call happened: keep the static model fresh for the next 5 minutes."""
        self._active_until = self._clock() + 300.0

    # ================================================================== lint, DRC, export, reload

    def lint_now(self) -> JsonDict:
        def run() -> JsonDict:
            self._require_board()
            with self._errors():
                self._read_static()
                self._refresh_overlay_layers()  # the user may have enabled a layer in KiCad
                assert self._session is not None
                self._reports.clear()
                self._update_current(self._session.live(), source="human")
            return self._snap_info

        return self._call(run, HUMAN_PRIORITY)

    def scratch_copy_text(self) -> str:
        """The board as the session holds it now (poses, tracks, vias, zones), as text.

        It is the same read the session makes for its own model (``board_text``): nothing is saved, no file is
        written, and an open KiCad dialog does not block it. The user's board file is not touched."""

        def run() -> str:
            self._require_board()
            assert self._bridge is not None
            with self._errors():
                return self._bridge.board_text()

        return self._call(run, AGENT_PRIORITY)

    def run_drc(self) -> str:
        def run() -> str:
            self._require_board()
            assert self._bridge is not None and self._read is not None and self._live is not None
            if self._tmp_dir is None:
                raise ServiceError("unavailable", "no temporary folder for DRC copies")
            job = self._jobs.new("drc", self.sid)
            folder = self._tmp_dir / f"drc-{job.id[4:]}"
            name = (self._board_path.stem if self._board_path is not None else "board") + ".kicad_pcb"
            copy = folder / name
            with self._errors():
                copy.parent.mkdir(parents=True, exist_ok=True)
                self._bridge.save_copy(str(copy))
            static, placement = self._read.static, self._placement_of(self._live)
            h = self._state_hash(placement)
            self._drc_running = job.id
            self._jobs.update(job, "running")
            self._emit("job", job=job.id, kind="drc", status="running")
            self._publish_snapshot()
            threading.Thread(
                target=self._drc_job,
                args=(job, folder, copy, static, placement, h),
                daemon=True,
                name=f"copperlint-drc-{job.id}",
            ).start()
            return job.id

        return self._call(run, HUMAN_PRIORITY)

    def _log_drc_allowed(
        self, report: Mapping[str, Any], violations: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """The DRC items that still count; each one a person allowed is logged with its entry."""
        entries = {str(a["id"]): str(a["entry"]) for a in report["body"].get("allowed", [])}
        kept: list[dict[str, Any]] = []
        for v in violations:
            entry = entries.get(str(v["id"]))
            if entry is None:
                kept.append(v)
            elif self._log is not None:
                self._log.append("drc_allowed", id=v["id"], entry=entry)
        return kept

    def _drc_job(
        self, job: Any, folder: Path, copy: Path, static: BoardStatic, placement: Placement, h: str
    ) -> None:
        from copperlint.flow.signoff import drc_items
        from copperlint.pipeline import PipelineError, overlap_enabled, run_drc

        assert self._ruleset is not None
        end: tuple[str, dict[str, Any]] | None = None
        try:
            cli = Path(self._opts.kicad_cli) if self._opts.kicad_cli else None
            details: dict[str, Any] = {}
            violations, dropped, version = run_drc(
                copy,
                static,
                placement,
                drop_overlap=overlap_enabled(self._ruleset, self._lint_intent),
                cli_path=cli,
                details=details,
            )
            report = self._call(lambda: self._lint(placement, external=violations), TICK_PRIORITY)
            violations = self._call(lambda: self._log_drc_allowed(report, violations), TICK_PRIORITY)
            by_rule: dict[str, int] = {}
            for v in violations:
                by_rule[str(v["rule"])] = by_rule.get(str(v["rule"]), 0) + 1
            result = {
                "state_hash": h,
                "drc_hard": sum(1 for v in violations if v["tier"] == "HARD"),
                "drc_soft": sum(1 for v in violations if v["tier"] != "HARD"),
                "by_rule": by_rule,
                "dropped": dict(dropped),
            }
            with self._snap_lock:
                self._drc[h] = {
                    "job": job.id,
                    "kicad_version": version,
                    "hard": result["drc_hard"],
                    "items": drc_items(violations, details),
                    "dropped": dict(dropped),
                }
                self._drc_reports[h] = report
            end = ("done", {"result": result})
        except (PipelineError, ServiceError, OSError) as exc:
            code = "unavailable" if "kicad-cli" in str(exc).lower() else "internal"
            end = ("failed", {"error": {"code": code, "message": str(exc)}})
        finally:
            # no longer running before the job ends, so a caller who sees it ended may run DRC again
            self._drc_running = None
            if end is not None:
                self._jobs.update(job, end[0], **end[1])
            shutil.rmtree(folder, ignore_errors=True)
            self._emit("job", job=job.id, kind="drc", status=self._jobs.get(job.id).status)
            try:
                self._call(self._publish_snapshot, TICK_PRIORITY)
            except ServiceError:
                pass

    # ================================================================== flow and placer

    def flow(self) -> JsonDict:
        """The schematic-to-placed-board flow of this board (``copperlint/flow@0``) and running jobs."""
        self._require_board()

        def run() -> JsonDict:
            from copperlint.daemon import planner
            from copperlint.flow.inputs import build
            from copperlint.flow.model import evaluate
            from copperlint.flow.signoff import open_hard
            from copperlint.flow.state import FlowState, StateError, load_state
            from copperlint.intent.lint import check, counts

            assert self._read is not None
            placement = self._placement_of(self._live) if self._live is not None else self._read.placement
            body = self._report.get("body", {}) if self._report else {}
            has_intent = self._intent_path is not None and self._intent_path.is_file()
            errors = 0
            if has_intent:
                errors = counts(check(self._intent_doc, planner.check_context(self.planner_inputs())))[
                    "error"
                ]
            records = planner.doc_store(self._data_dir).records() if self._data_dir is not None else []
            state = body.get("state_hash")
            drc = self._drc.get(state) if isinstance(state, str) else None
            try:
                kept = load_state(self._board_path) if self._board_path is not None else FlowState()
            except StateError:
                kept = FlowState()
            drc_hard, excluded = None, 0
            if drc is not None:
                drc_hard, excluded = int(drc["hard"]), 0
                if "items" in drc:
                    drc_hard, excluded = open_hard(drc["items"], kept.drc_exclusions)
            intent = self._intent_path
            if intent is None and self._board_path is not None:
                intent = self._board_path.parent / "copperlint" / "design_intent.yaml"
            fi = build(
                mode="live" if self.mode == "live" else "offline",
                board_path=str(self._board_path) if self._board_path is not None else None,
                intent_path=str(intent) if intent is not None else None,
                static=self._read.static,
                placement=placement,
                warnings=[w.kind for w in self._read.warnings],
                report_body=body,
                intent_doc=self._intent_doc if has_intent else None,
                intent_errors=errors,
                records=records,
                drc_hard=drc_hard,
                drc_excluded=excluded,
                signoff=kept.signoff,
                skipped=kept.skipped,
                assembly_path=None if (plan_path := self.assembly_plan_path()) is None else str(plan_path),
                assembly_doc=self._assembly_doc_or_none(),
            )
            out = evaluate(fi)
            out["running"] = {"place": self._place_running, "drc": self._drc_running}
            return out

        return self._call(run, HUMAN_PRIORITY)

    def skip_stage(self, stage: str, by: str | None, note: str, skip: bool) -> JsonDict:
        """A person skips a flow stage (or takes the skip back): ``<board dir>/copperlint/flow.yaml``."""
        self._require_board()
        from copperlint.flow.state import StateError, set_skip

        if self._board_path is None:
            raise ServiceError("unavailable", "this session has no board folder for the flow file")
        try:
            set_skip(self._board_path, stage, by=by, note=note, skip=skip)
        except StateError as exc:
            raise ServiceError("invalid_arguments", str(exc)) from exc
        except OSError as exc:
            raise ServiceError("internal", f"cannot write the flow file: {exc}") from exc
        if self._log is not None:
            self._log.append("flow_skip", stage=stage, skip=skip, by=by or "")
        self._emit("flow", stage=stage, skipped=skip)
        return self.flow()

    def _parked_uuids(self, static: BoardStatic, placement: Placement) -> frozenset[str]:
        """Held parts that sit wholly off the board and may be placed (and then released): dropped beside
        the board after an update from the schematic. Not those held on purpose, and not the parts of a
        pending bulk change, which stay held until a person decides. The placer and the assembly
        runner both use this."""
        from copperlint.flow.inputs import off_board_rows

        assert self._session is not None
        pending = self._session.pending_bulk
        undecided = frozenset(pending.uuids) if pending is not None else frozenset()
        held = self._session.held() - self._held_on_purpose - undecided
        return frozenset(
            static.footprints[i].fp_uuid
            for i in off_board_rows(static, placement)
            if static.footprints[i].fp_uuid in held
        )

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
        hand_cluster: str | None = None,
        may_move_mine: bool = False,
    ) -> str:
        """Start a placer job on the board as it is now; the result is applied as one undoable step.

        ``mode`` None: scratch when more than half of the movable parts lie outside the board outline, else
        improve; the result says which ran and why. ``time_cap_s``: wall-time cap; at the cap the incumbent is
        applied and the result says it was capped. ``cancel_job`` stops a running job and applies nothing.

        Parts held by the session (moved by the user, or locked) stay where they are, and so do parts with
        copper attached (the live board keeps its routing). A held part that sits wholly off the board is only
        parked there (dropped beside the board after an update from the schematic): the placer may place it
        (unless it belongs to a pending bulk change, which stays held until the person decides),
        and once placed it is no longer held. When the board changes while the placer runs, the job fails
        with ``stale_state`` and nothing is applied.

        ``preview``: the job stops before applying; its result holds the moves, and ``apply_place_preview``
        applies exactly those poses, as one step, if the board is still as it was. Nothing moves before.

        Parts of groups a person places (open hand groups, done ``person_inside`` groups) stay where they are,
        for every actor. ``hand_cluster`` (a person's suggestion for that group): its own parts are free to
        move, those the person holds only with ``may_move_mine``."""
        from copperlint.placing import PATTERN_MODES
        from copperlint.solver.place.config import MODES

        if patterns not in PATTERN_MODES:
            raise ServiceError("invalid_arguments", f"patterns must be one of {', '.join(PATTERN_MODES)}")
        if mode is not None and mode not in MODES:
            raise ServiceError("invalid_arguments", f"mode must be one of {', '.join(MODES)}")
        if time_cap_s is not None and not 0 < time_cap_s <= 3600:
            raise ServiceError("invalid_arguments", "time_cap_s must be between 0 and 3600 seconds")
        if not 0 <= seed < 2**31:
            raise ServiceError("invalid_arguments", "seed must be between 0 and 2**31 - 1")

        def run() -> str:
            self._require_board()
            self._check_write(actor)
            self._refuse_pending(actor)
            if self._place_running is not None:
                raise ServiceError(
                    "unavailable", "the placer is already running", details={"job": self._place_running}
                )
            with self._errors():
                self._ensure_fresh()
            assert self._read is not None and self._live is not None and self._session is not None
            from copperlint.flow.inputs import off_board_rows
            from copperlint.part_gap import assembled_gap
            from copperlint.placing import DEFAULT_BUDGET, choose_mode, with_pattern_bodies
            from copperlint.solver.place import PlaceConfig
            from copperlint.solver.place.constraints import build_constraints

            static = self._read.static
            placement = self._placement_of(self._live)
            held = self._session.held()
            parked = self._parked_uuids(static, placement)
            held_keys = {fp.key for fp in static.footprints if fp.fp_uuid in held - parked}
            hand_fixed = set(self._hand_fixed_for("agent:placer"))
            if hand_cluster is not None:
                group, mine = self._assembly().hand_group_keys(hand_cluster)
                hand_fixed -= group
                if may_move_mine:
                    held_keys -= mine
            cfg = PlaceConfig(
                mode=mode or "improve",  # pyright: ignore[reportArgumentType]
                seed=seed,
                held=tuple(sorted(held_keys | hand_fixed)),
                max_candidates=DEFAULT_BUDGET,
                time_cap_s=time_cap_s,
            )
            if mode is None:
                cons = build_constraints(
                    static, placement, self._read.routing, self._lint_intent, self._facts, cfg
                )
                movable = [i for i in range(len(static.footprints)) if not cons.frozen(i)]
                outside = set(off_board_rows(static, placement))
                chosen, why = choose_mode(
                    len(movable),
                    sum(1 for i in movable if i in outside),
                    found_placement(self._intent_doc) == "ignore",
                )
                cfg = replace(cfg, mode=chosen)  # pyright: ignore[reportArgumentType]
                launch: JsonDict = {"mode": chosen, "mode_chosen": True, "mode_reason": why}
            else:
                launch = {"mode": cfg.mode, "mode_chosen": False, "mode_reason": "given by the caller"}
            if scope is not None:
                cfg = self._scoped_config(cfg, scope, slack, static, placement)
            cfg, notes = with_pattern_bodies(static, placement, self._lint_intent, cfg, patterns)
            if cfg.bodies:
                launch["patterns_held"] = [b.id for b in cfg.bodies]
            if notes:
                launch["pattern_notes"] = list(notes)
            has_plan = self.assembly_plan_path() is not None
            plan_doc = self._assembly()._store_for().read() if has_plan else None
            gap = assembled_gap(plan_doc, self._board_path)
            if gap is not None:
                launch["part_gap_mm"] = nm_to_mm(gap)
            start = str(self._report["body"]["state_hash"])
            job = self._jobs.new("place", self.sid, mode=cfg.mode, seed=seed, actor=actor, launch=launch)
            self._place_running = job.id
            self._jobs.update(job, "running")
            self._emit("job", job=job.id, kind="place", status="running")
            threading.Thread(
                target=self._place_job,
                args=(
                    job,
                    cfg,
                    static,
                    placement,
                    self._read.routing,
                    start,
                    actor,
                    parked,
                    note,
                    preview,
                    gap,
                ),
                daemon=True,
                name=f"copperlint-place-{job.id}",
            ).start()
            return job.id

        return self._call(run, AGENT_PRIORITY if is_agent(actor) else HUMAN_PRIORITY)

    def _place_job(
        self,
        job: Any,
        cfg: Any,
        static: BoardStatic,
        placement: Placement,
        routing: Any,
        start: str,
        actor: str,
        parked: frozenset[str] = frozenset(),
        note: str | None = None,
        preview: bool = False,
        gap_nm: int | None = None,
    ) -> None:
        """``gap_nm``: the gap between parts the search keeps on an assembled board; lint is not changed."""
        from copperlint.part_gap import spaced
        from copperlint.solver.place import place

        assert self._ruleset is not None
        rs = self._ruleset if gap_nm is None else spaced(self._ruleset, gap_nm)
        t0 = time.monotonic()
        recs: list[Any] = []

        def progress() -> JsonDict:
            base = recs[0].progress() if recs else {"stage": "preparing", "stage_index": 0, "stages": 5}
            if not recs:
                base = {**base, "candidates_used": 0, "candidates_max": int(cfg.max_candidates)}
            return {**base, "elapsed_s": round(time.monotonic() - t0, 1)}

        job.progress = progress
        launch: JsonDict = dict(job.meta.get("launch") or {})
        end: tuple[str, dict[str, Any]] | None = None
        try:
            # no LINT_LOCK: the placer reads the facts already derived and writes no shared cache
            res = place(
                static,
                placement,
                routing,
                self._lint_intent,
                self._fab_doc,
                rs,
                self._facts,
                cfg,
                clock=time.monotonic if cfg.time_cap_s is not None else None,
                cancel=job.cancel.is_set,
                on_recorder=recs.append,
            )

            def apply() -> JsonDict:
                if job.cancel.is_set():  # last look before the step starts; once it starts it is whole
                    raise _PlaceCancelled
                if preview:
                    return self._preview_placed(job.id, res, cfg, start, actor, parked, note)
                return self._apply_placed(res, cfg, start, actor, parked, note)

            result = self._call(apply, AGENT_PRIORITY if is_agent(actor) else HUMAN_PRIORITY)
            capped = bool(res.recorder.time_capped)
            result = {
                **result,
                **launch,
                "time_cap_s": cfg.time_cap_s,
                "time_capped": capped,
                "stopped": "time_cap" if capped else ("budget" if res.recorder.exhausted else "converged"),
            }
            end = ("done", {"result": result})
        except _PlaceCancelled:
            cancelled = {"mode": cfg.mode, "applied": False, "cancelled": True, "txn_state": "none", **launch}
            end = ("cancelled", {"result": cancelled})
        except ServiceError as exc:
            end = ("failed", {"error": {"code": exc.code, "message": exc.message}})
        except (ValueError, NotImplementedError) as exc:
            end = ("failed", {"error": {"code": "internal", "message": str(exc)}})
        except Exception as exc:  # noqa: BLE001 - the job must end
            _log.exception("placer job failed in session %s", self.sid)
            end = ("failed", {"error": {"code": "internal", "message": str(exc)}})
        finally:
            # free the placer before the job ends: a caller who sees the job ended may start the next one
            self._place_running = None
            if end is not None:
                self._jobs.update(job, end[0], **end[1])
            self._emit("job", job=job.id, kind="place", status=self._jobs.get(job.id).status)
            try:
                self._call(self._publish_snapshot, TICK_PRIORITY)
            except ServiceError:
                pass

    # ------------------------------------------------------------------ preview before apply (the window)

    def _expire_previews(self) -> None:
        now = self._clock()
        for key in [k for k, r in self._previews.items() if now - r.at > PREVIEW_KEEP_S]:
            del self._previews[key]
            self._hand_previews.pop(key, None)

    def _moves_view(self, current: Placement, rows: Mapping[int, tuple[int, int, int]]) -> JsonDict:
        """What a step would do, without doing it: each part's move (KiCad board mm and degrees), the
        score now and as the lint rates the board after the step, and the HARD findings the step would add.
        ``rows``: row -> final (x, y, rot) in board-local nm and mdeg. Runs on the session's thread."""
        assert self._read is not None
        static = self._read.static
        ox, oy = static.origin
        final = _with_poses(current, rows)
        before = self._report["body"]
        after = self._lint(final)["body"]
        moves: list[JsonDict] = []
        for i, (x, y, rot) in sorted(rows.items()):
            cx, cy, cr = int(current.x[i]), int(current.y[i]), int(current.rot[i])
            if (x, y, rot) == (cx, cy, cr):
                continue
            moves.append(
                {
                    "ref": static.footprints[i].ref,
                    "from_mm": [nm_to_mm(cx + ox), nm_to_mm(cy + oy)],
                    "to_mm": [nm_to_mm(x + ox), nm_to_mm(y + oy)],
                    "rot_from": mdeg_to_deg(cr),
                    "rot_to": mdeg_to_deg(rot),
                    "dist_mm": round(math.hypot(x - cx, y - cy) / 1e6, 3),
                }
            )
        sb, sa = score_view(before["summary"]), score_view(after["summary"])
        diff = violation_diff(before["violations"], after["violations"])
        old = {v["id"] for v in before["violations"]}
        new_hard = [
            {"id": v["id"], "rule": v["rule"], "refs": list(v.get("refs", []))}
            for v in after["violations"]
            if v["tier"] == "HARD" and v["id"] not in old
        ]
        return {
            "moves": moves,
            "score_before": sb,
            "score_after_est": sa,
            "delta": delta_view(sb, sa),
            "new_hard": new_hard,
            "would_raise_hard": sa["hard"] > sb["hard"],
            "violations": {"counts": diff["counts"]},
        }

    def _preview_placed(
        self, key: str, res: Any, cfg: Any, start: str, actor: str, parked: frozenset[str], note: str | None
    ) -> JsonDict:
        """Worker thread: the placer's moves as a preview. Nothing is sent to KiCad."""
        assert self._session is not None and self._read is not None and self._live is not None
        with self._errors():
            self._ensure_fresh()
        if self._report["body"]["state_hash"] != start:
            raise ServiceError(
                "stale_state",
                "the board changed while the placer ran; nothing was applied, run it again",
                details={"current_state_hash": self._report["body"]["state_hash"]},
            )
        static = self._read.static
        current = self._placement_of(self._live)
        parked = parked & self._parked_uuids(static, current)
        held = self._session.held() - parked
        poses = {
            i: (int(res.placement.x[i]), int(res.placement.y[i]), int(res.placement.rot[i]))
            for i in sorted(res.moved)
            if static.footprints[i].fp_uuid not in held
        }
        view = self._moves_view(current, poses)
        self._expire_previews()
        self._previews[key] = _PreviewRec("place", self._clock(), start, actor, (res, cfg, parked, note))
        return {
            "mode": cfg.mode,
            "seed": cfg.seed,
            "applied": False,
            "preview": view,
            "start_state_hash": start,
            "unplaceable": [static.footprints[i].ref for i, _ in res.unplaceable],
            "frozen": _frozen_counts(res),
            "txn_state": "none",
        }

    def _take_preview(self, kind: str, key: str, expected: str) -> _PreviewRec:
        """The stored preview ``key``, if it is still good: not older than ten minutes and the board is still
        in the state it was made on and the person saw (``expected``). Else ``board_changed`` /
        ``not_found``."""
        self._expire_previews()
        rec = self._previews.get(key)
        if rec is None or rec.kind != kind:
            raise ServiceError(
                "not_found",
                f"no preview {key}: it was applied, discarded or is older than ten minutes",
                http_status=404,
            )
        with self._errors():
            self._ensure_fresh()
        now = str(self._report["body"]["state_hash"])
        if expected != rec.start or now != rec.start:
            raise ServiceError(
                "board_changed",
                "the board changed since the preview was made; nothing was applied, run it again",
                details={"current_state_hash": now},
            )
        return rec

    def apply_place_preview(self, job: str, expected_state_hash: str, actor: str) -> JsonDict:
        """Apply exactly the poses of a placer preview, as one undoable step with the HARD gate."""

        def run() -> JsonDict:
            self._require_board()
            self._check_write(actor)
            self._refuse_pending(actor)
            hand_cid = self._hand_previews.get(job)
            if hand_cid is not None:
                self._assembly().hand_scope(hand_cid, None)  # a suggestion needs its group still open
            rec = self._take_preview("place", job, expected_state_hash)
            res, cfg, parked, note = rec.payload
            out = self._apply_placed(res, cfg, rec.start, actor, parked, note)
            del self._previews[job]
            self._hand_previews.pop(job, None)
            if hand_cid is not None and out.get("applied") and out.get("moved_refs"):
                try:
                    out["hand"] = self._assembly().hand_applied(hand_cid, None, actor)
                except ServiceError as exc:  # the board is changed; only the plan record is missing
                    out["hand"] = {"recorded": False, "code": exc.code}
            return out

        return self._call(run, HUMAN_PRIORITY)

    def discard_preview(self, key: str) -> JsonDict:
        def run() -> JsonDict:
            self._hand_previews.pop(key, None)
            return {"discarded": self._previews.pop(key, None) is not None}

        return self._call(run, HUMAN_PRIORITY)

    def preview_poses(self, poses: Mapping[int, tuple[int, int, int]], expected_state: str) -> JsonDict:
        """The preview of an assembly step's poses (board-local nm, mdeg); refuses a stale card."""

        def run() -> JsonDict:
            assert self._live is not None
            with self._errors():
                self._ensure_fresh()
            if str(self._report["body"]["state_hash"]) != expected_state:
                raise ServiceError(
                    "stale_state", "the board changed since the card", retryable=True,
                    details={"current_state_hash": self._report["body"]["state_hash"]},
                )  # fmt: skip
            return self._moves_view(self._placement_of(self._live), poses)

        return self._call(run, HUMAN_PRIORITY)

    def keep_step_preview(self, key: str, start: str, actor: str, args: Mapping[str, Any]) -> None:
        """Remember an assembly step's answer so ``apply`` can replay it on the same board state."""

        def run() -> None:
            self._expire_previews()
            self._previews[key] = _PreviewRec("step", self._clock(), start, actor, dict(args))

        self._call(run, HUMAN_PRIORITY)

    def take_step_preview(self, key: str, expected_state_hash: str) -> Mapping[str, Any]:
        def run() -> Mapping[str, Any]:
            rec = self._take_preview("step", key, expected_state_hash)
            del self._previews[key]
            return rec.payload

        return self._call(run, HUMAN_PRIORITY)

    def current_hash(self) -> str:
        return self._call(lambda: str(self._report["body"]["state_hash"]), HUMAN_PRIORITY)

    # ------------------------------------------------------------------ what the part menu and dialogs read

    def part_pose(self, token: str, other: str | None = None) -> JsonDict:
        """One part as it is now (KiCad board mm, degrees, side, lock), and with ``other`` the pad-centre
        distance between the two parts (through the board when they are on different sides)."""

        def run() -> JsonDict:
            from copperlint.rules.builtin._prox import pad_centre
            from copperlint.rules.tokens import resolve_token

            self._require_board()
            with self._errors():
                self._ensure_fresh()
            assert self._read is not None and self._live is not None
            static = self._read.static
            placement = self._placement_of(self._live)
            ox, oy = static.origin

            def row_of(tok: str) -> int:
                row = resolve_token(static, self._intent_doc, tok)
                if row is None:
                    raise ServiceError("unknown_component", f"there is no single part {tok} on the board")
                return row

            def pose(row: int) -> tuple[int, int, int, int]:
                return (
                    int(placement.x[row]),
                    int(placement.y[row]),
                    int(placement.rot[row]),
                    int(placement.side[row]),
                )

            row = row_of(token)
            x, y, rot, side = pose(row)
            out: JsonDict = {
                "id": static.footprints[row].key,
                "ref": static.footprints[row].ref,
                "x_mm": nm_to_mm(x + ox),
                "y_mm": nm_to_mm(y + oy),
                "rot_deg": mdeg_to_deg(rot),
                "side": "bottom" if side else "top",
                "locked": bool(placement.locked[row]),
                "reach_mm": _reach_mm(static.footprints[row]),
            }
            if other is not None:
                row_b = row_of(other)
                fa, fb = static.footprints[row], static.footprints[row_b]
                pa, pb = pose(row), pose(row_b)
                best: int | None = None
                for i in range(len(fa.pads)):
                    for j in range(len(fb.pads)):
                        d = through_board(
                            pad_centre(fa, i, pa),
                            pa[3],
                            pad_centre(fb, j, pb),
                            pb[3],
                            static.stackup.board_thickness,
                        )
                        best = d if best is None else min(best, d)
                out["other"] = {"id": fb.key, "ref": fb.ref}
                out["distance_mm"] = None if best is None else nm_to_mm(best)
            return out

        return self._call(run, HUMAN_PRIORITY)

    def hard_under_intent(self, doc: Mapping[str, Any]) -> JsonDict:
        """The HARD count of the board as it is now, with the intent as it is and as ``doc`` would make it
        (a dry run: nothing is written, the session's report is untouched)."""

        def run() -> JsonDict:
            self._require_board()
            assert self._read is not None and self._live is not None and self._ruleset is not None
            placement = self._placement_of(self._live)
            from copperlint.pipeline import load_intent

            intent: Mapping[str, Any] = load_intent(doc)  # as the session reads it: rejected entries out
            if self._opts.project_exclusions and self._board_path is not None and self.mode != "report":
                from copperlint.io.kicad_file.project_exclusions import (
                    apply_to_intent,
                    load_exclusions,
                    resolve_exclusions,
                )

                outcome = resolve_exclusions(self._read.static, load_exclusions(self._board_path))
                intent = apply_to_intent(intent, outcome)
            with LINT_LOCK:
                report = lint(
                    self._read.static, placement, self._read.routing, intent, self._fab_doc, self._ruleset,
                    generated_at=_iso(_utc_now()), session=self.sid, facts=self._facts,
                )  # fmt: skip
            now = self._report["body"]["summary"]
            then = report["body"]["summary"]
            return {
                "hard_before": int(now["hard"]),
                "hard_after": int(then["hard"]),
                "allowed_after": len(report["body"].get("allowed", [])),
            }

        return self._call(run, HUMAN_PRIORITY)

    def cancel_job(self, job: str, actor: str = "human") -> JsonDict:
        """Ask a running placer job of this board session to stop; it ends ``cancelled`` with nothing applied.
        An agent cannot cancel a job a person started. A job that has finished is returned as it is. Waits a
        moment for the job to wind down."""
        found = self._jobs.get(job)
        if found.session != self.sid:
            raise ServiceError("not_found", f"no job {job} in this board session", http_status=404)
        if is_agent(actor) and not is_agent(str(found.meta.get("actor", ""))):
            raise ServiceError(
                "forbidden", f"{job} was started by a person; only the person can stop it", http_status=403
            )
        if found.kind == "map":
            self._cancel_map_job(found)
            return found.view()
        if found.kind not in ("place", "assembly"):
            raise ServiceError(
                "invalid_arguments",
                f"{job} is not a placer, assembly or map job; only those can be cancelled",
            )
        if found.status in ("queued", "running"):
            found.cancel.set()
            deadline = time.monotonic() + 3.0
            while found.status in ("queued", "running") and time.monotonic() < deadline:
                time.sleep(0.05)
        return found.view()

    def _apply_placed(
        self,
        res: Any,
        cfg: Any,
        start: str,
        actor: str,
        parked: frozenset[str] = frozenset(),
        note: str | None = None,
    ) -> JsonDict:
        """Worker thread: send the placer's poses to KiCad as one step, if the board is still as it was.

        ``parked``: held parts that sat off the board; the placer may move them, and their hold ends."""
        assert self._session is not None and self._read is not None
        self._check_write(actor)
        with self._errors():
            self._ensure_fresh()
        before = self._report["body"]
        if before["state_hash"] != start:
            raise ServiceError(
                "stale_state",
                "the board changed while the placer ran; nothing was applied, run it again",
                details={"current_state_hash": before["state_hash"]},
            )
        static = self._read.static
        ox, oy = static.origin
        final = res.placement
        # a part a person held while the placer ran is no longer parked: it stays and keeps its hold
        assert self._live is not None
        parked = parked & self._parked_uuids(static, self._placement_of(self._live))
        held = self._session.held() - parked
        transforms = tuple(
            FootprintTransform(
                static.footprints[i].fp_uuid,
                x=int(final.x[i]) + ox,
                y=int(final.y[i]) + oy,
                rot=int(final.rot[i]),
            )
            for i in sorted(res.moved)
            if static.footprints[i].fp_uuid not in held
        )
        score_before = score_view(before["summary"])
        out: JsonDict = {
            "mode": cfg.mode,
            "seed": cfg.seed,
            "start_state_hash": start,
            "score_before": score_before,
            "unplaceable": [static.footprints[i].ref for i, _ in res.unplaceable],
            "frozen": _frozen_counts(res),
            **({"notes": list(res.notes)} if res.notes else {}),
        }
        if not transforms:
            return {
                **out,
                "applied": False,
                "moved_refs": [],
                "score_after": score_before,
                "state_hash_after": start,
                "txn_state": "none",
            }
        text = f"copperlint: placer {cfg.mode}, {len(transforms)} parts"[:80]
        placed = sorted(u for u in (t.uuid for t in transforms) if u in parked)
        result, tx, outcome = self._run_step(
            Step(transforms=transforms, message=text), actor, text, release=placed, note=note
        )
        if placed and (outcome is None or outcome.committed or outcome.pending):
            # placed by the placer now, not by the user: an agent may move them from here
            self._session.session_held.difference_update(placed)
            if self._log is not None:
                self._log.append("hold_released", ids=placed, reason="parked_part_placed")
            self._publish_snapshot()
        now = self._report["body"]
        txn_state = _txn_state(outcome)
        return {
            **out,
            "applied": outcome is None or outcome.committed or outcome.pending,
            "moved_refs": self._refs_of(result.moved),
            "score_after": score_view(now["summary"]),
            "state_hash_after": now["state_hash"],
            "txn_state": txn_state,
            "txn": self._txn_view(tx, outcome),
            "checkpoint": self._session.checkpoints[-1].id if self._session.checkpoints else 0,
        }

    # ================================================================== staged assembly

    def _scoped_config(
        self, cfg: Any, scope: Mapping[str, Any], slack: str, static: BoardStatic, placement: Placement
    ) -> Any:
        """``run_placer`` with a scope: only the named parts may move; with ``slack: plan`` each part of a
        staged or placed cluster is tethered to where it is, at the plan's slack for that state."""
        from copperlint.assembling import AssemblyError
        from copperlint.intent.assembly import model as amodel
        from copperlint.rules.tokens import resolve_token

        rows: set[int] = set()
        plan = None
        doc = self._assembly().plan_doc()
        if doc is not None:
            try:
                plan = amodel.load_plan(
                    doc,
                    static,
                    self._lint_intent,
                    board_file=self._board_path.name if self._board_path else None,
                )
            except amodel.PlanError as exc:
                raise ServiceError(exc.code, f"{exc.path}: {exc.message}") from exc
        if "cluster" in scope:
            if plan is None:
                raise ServiceError("no_plan", "there is no assembly plan for a cluster scope")
            top = plan.cluster(str(scope["cluster"]))
            if top is None:
                raise ServiceError("unknown_cluster", f"no cluster {scope['cluster']}")
            stack = [top]
            while stack:
                c = stack.pop()
                rows |= set(c.rows)
                stack += [x for x in (plan.cluster(i) for i in c.children) if x is not None]
        else:
            for tok in scope.get("refs", scope.get("ids", ())):
                row = static.index.get(tok)
                if row is None:
                    row = resolve_token(static, self._lint_intent, tok)
                if row is None:
                    raise ServiceError(
                        "unknown_component", f"no unique component {tok!r}", details={"ids": [tok]}
                    )
                rows.add(row)
        del AssemblyError
        tethers: list[tuple[str, int, int, int]] = []
        if slack == "plan" and plan is not None:
            state = {m.row: c.status for c in plan.clusters for m in c.members if m.row is not None}
            for r in sorted(rows):
                st = {"staged": "assemble", "placed": "floorplan"}.get(state.get(r, ""))
                radius = plan.slack_nm(r, st) if st else None
                if radius is not None:
                    tethers.append(
                        (static.footprints[r].key, int(placement.x[r]), int(placement.y[r]), radius)
                    )
        return replace(
            cfg, scope=tuple(sorted(static.footprints[r].key for r in rows)), tethers=tuple(tethers)
        )

    def assembly_plan_path(self) -> Path | None:
        """``assembly.yaml`` beside the intent file (or the default ``copperlint/`` folder of the board)."""
        path = self._intent_path
        if path is None and self._board_path is not None:
            path = self._board_path.parent / "copperlint" / "design_intent.yaml"
        return None if path is None else Path(path).parent / "assembly.yaml"

    def _assembly(self) -> Any:
        svc = getattr(self, "_asm_service", None)
        if svc is None:
            from copperlint.daemon.assembly import AssemblyService

            svc = AssemblyService(self)
            self._asm_service = svc
        return svc

    def assembly_snapshot(self) -> Any:
        """The board as the assembly runner needs it (worker thread): static, poses, inputs, frozen rows."""
        from copperlint.assembling import Snapshot
        from copperlint.part_gap import board_gap

        def run() -> Any:
            self._require_board()
            with self._errors():
                self._ensure_fresh()
            assert self._read is not None and self._live is not None and self._session is not None
            assert self._ruleset is not None
            static = self._read.static
            placement = self._placement_of(self._live)
            held = self._session.held()
            parked_uuids = self._parked_uuids(static, placement)
            parked = {i for i, fp in enumerate(static.footprints) if fp.fp_uuid in parked_uuids}
            frozen = {i for i, fp in enumerate(static.footprints) if fp.fp_uuid in held} - parked
            return Snapshot(
                static, placement, self._read.routing, self._lint_intent, self._fab_doc, self._ruleset,
                self._facts, frozenset(frozen), frozenset(parked),
                str(self._report["body"]["state_hash"]),
                int(self._report["body"]["summary"]["hard"]),
                self._board_path.name if self._board_path is not None else "",
                track_gap_nm=board_gap(self._board_path),
            )  # fmt: skip

        return self._call(run, AGENT_PRIORITY)

    def clear_board(self, release: Sequence[str], actor: str) -> JsonDict:
        """Take every part that may move off the board into a grid beside the outline, as ONE transaction (one
        undo step in KiCad; the session copy offline). The only commit that keeps a HARD rise: the parts
        are off the board on purpose, so HARD-OUTLINE rises until they are placed again.

        A person's action: an agent actor is refused here as well as at the route. Never moves a part locked
        in KiCad or by the intent, nor a held part the person did not release (``release``: component ids of
        holds to give up, applied once the commit went through). Report sessions refuse."""
        from copperlint.solver.actions import frozen_rows
        from copperlint.solver.assemble.clear import clear_grid
        from copperlint.solver.assemble.stage import NoStagingSpace

        if is_agent(actor):
            raise ServiceError("forbidden", "only a person can clear the board, in the copperlint window")

        def run() -> JsonDict:
            self._check_write(actor)
            self._require_board()
            with self._errors():
                self._ensure_fresh()
            assert self._session is not None and self._log is not None and self._live is not None
            if self._session.open_transaction is not None:
                raise ServiceError(
                    "transaction_open", "a transaction is open; commit or roll it back first",
                    details={"owner": self._tx_owner},
                )  # fmt: skip
            static = self._static
            ox, oy = static.origin
            placement = self._placement_of(self._live)
            session_held = frozenset(self._session.session_held)
            free = frozenset(u for u in self._uuids_of(release) if u in session_held)
            blocked = self._session.held() - free
            frozen = frozen_rows(static, placement, self._intent_doc)
            rows = [
                i for i, fp in enumerate(static.footprints) if i not in frozen and fp.fp_uuid not in blocked
            ]
            try:
                grid = clear_grid(static, placement, rows)
            except NoStagingSpace as exc:
                raise ServiceError(exc.code, str(exc)) from exc
            transforms = tuple(
                FootprintTransform(static.footprints[r].fp_uuid, x=p[0] + ox, y=p[1] + oy)
                for r, p in sorted(grid.items())
            )
            if not transforms:
                return {"session": self.sid, "committed": True, "moved": [], "released": [],
                        "hard_before": None, "hard_after": None, "expected_hard_rise": False}  # fmt: skip
            step = Step(transforms=transforms, message="copperlint: clear the board")
            with self._errors(), self._retry_for(actor):
                tx = self._begin_tx("clear the board", actor, auto=False)
            n_cp = len(self._session.checkpoints)
            try:
                with self._errors(), self._retry_for(actor):
                    result = tx.step(step, release=sorted(free))
            except BaseException:
                self._tx_owner = None
                if tx.state is TxState.OPEN and tx.steps == 0:
                    tx.abandon("step_failed")
                    self._emit("txn", id=tx.id, owner=None, state="empty")
                raise
            for cp in self._session.checkpoints[n_cp:]:
                self._cp_actor[cp.id] = actor
            with self._errors():
                outcome = self._commit_tx(tx, actor, allow_hard_rise="clear_the_board")
            moved_refs = self._refs_of(result.moved)
            released = [u for u in sorted(free) if u in set(result.moved)]
            if released:
                self._session.session_held.difference_update(released)
                self._agent_locks.difference_update(released)
                self._held_on_purpose.difference_update(released)
                self._log.append("hold_released", ids=released, reason="clear_the_board")
            self._log.append(
                "clear_the_board", actor=actor, txn=tx.id, hard_before=outcome.hard_before,
                hard_after=outcome.hard_after, moved=moved_refs, released=self._refs_of(released),
            )  # fmt: skip
            self._publish_snapshot()
            return {
                "session": self.sid,
                "committed": outcome.committed,
                "moved": moved_refs,
                "released": self._refs_of(released),
                "hard_before": outcome.hard_before,
                "hard_after": outcome.hard_after,
                "txn": self._txn_view(tx, outcome),
                "expected_hard_rise": outcome.hard_after > outcome.hard_before,
                "note": "HARD findings (HARD-OUTLINE) rise on purpose: the parts are off the board until "
                "they are placed again. One undo step in KiCad reverses it.",
            }

        return self._call(run, HUMAN_PRIORITY)

    def assembly_commit(
        self, poses: Mapping[int, tuple[int, int, int]], label: str, release: Sequence[int],
        expected_state: str, actor: str,
    ) -> Any:  # fmt: skip
        """One assembly step as one undoable commit with the HARD gate; refuses a stale state or an open
        transaction (a step needs its own gate)."""
        from copperlint.assembling import Commit

        def run() -> Any:
            self._check_write(actor)
            with self._errors():
                self._ensure_fresh()
            assert self._session is not None and self._read is not None and self._live is not None
            if str(self._report["body"]["state_hash"]) != expected_state:
                raise ServiceError(
                    "stale_state", "the board changed since the card", retryable=True,
                    details={"current_state_hash": self._report["body"]["state_hash"]},
                )  # fmt: skip
            if self._session.open_transaction is not None:
                raise ServiceError(
                    "transaction_open", "a transaction is open; commit or roll it back first",
                    details={"owner": self._tx_owner},
                )  # fmt: skip
            static = self._read.static
            ox, oy = static.origin
            held = self._session.held()
            # ``release`` names the parts parked when the card was prepared; a part the person held since
            # (or that a pending bulk change now covers) is no longer parked, so it stays where it is
            parked = self._parked_uuids(static, self._placement_of(self._live))
            free = {static.footprints[r].fp_uuid for r in release} & parked
            if any(static.footprints[r].fp_uuid in held - free for r in poses):
                raise ServiceError(
                    "stale_state", "a part of this step was held since the card; prepare it again",
                    retryable=True,
                    details={"current_state_hash": self._report["body"]["state_hash"]},
                )  # fmt: skip
            transforms = tuple(
                FootprintTransform(static.footprints[r].fp_uuid, x=p[0] + ox, y=p[1] + oy, rot=p[2])
                for r, p in sorted(poses.items())
                if static.footprints[r].fp_uuid not in held or static.footprints[r].fp_uuid in free
            )
            if not transforms:
                return Commit(True, None, None, 0)
            placed = sorted(free & {t.uuid for t in transforms})
            result, tx, outcome = self._run_step(
                Step(transforms=transforms, message=label), actor, label, release=placed,
                note=self._asm_notes.get(actor),
            )  # fmt: skip
            waits = outcome is not None and outcome.pending
            ok = outcome is None or outcome.committed
            if waits:
                self._pending_release, self._asm_txn = tuple(placed), tx.id
            if placed and (ok or waits):
                self._session.session_held.difference_update(placed)
                if self._log is not None:
                    self._log.append("hold_released", ids=placed, reason="parked_part_placed")
                self._publish_snapshot()
            return Commit(
                ok, None if outcome is None else outcome.hard_before,
                None if outcome is None else outcome.hard_after, len(result.moved), self._txn_view(tx, outcome),  # noqa: E501
                waits,
            )  # fmt: skip

        return self._call(run, AGENT_PRIORITY if is_agent(actor) else HUMAN_PRIORITY)

    def get_assembly(
        self,
        kind: str,
        cluster: str | None,
        cursor: str | None,
        actor: str = "cli",
        *,
        compact: bool = False,
        ids: bool = False,
    ) -> JsonDict:
        out = self._assembly().get(kind, cluster, cursor, actor, compact=compact, ids=ids)
        return {"session": self.sid, **out}

    # ------------------------------------------------------------------ placement variants

    def variants_run(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """Start a variants run (a job); nothing is applied. Agents may run it."""
        self._require_board()
        return {"session": self.sid, **self._assembly().variants().run(args, actor)}

    def variants_route(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """Make the full routing preview of one variant (a job)."""
        self._require_board()
        return {"session": self.sid, **self._assembly().variants().route(args, actor)}

    def variants_svg(self, scope: str, vid: str, opts: Mapping[str, Any]) -> str:
        self._require_board()
        return str(self._assembly().variants().board_svg(scope, vid, opts))

    def variants_route_doc(self, scope: str, vid: str) -> JsonDict:
        return self._assembly().variants().route_doc(scope, vid)

    def variants_preview(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """A person's preview of one variant: moves, score change, new HARD. Nothing is applied."""
        self._require_board()
        if self._pending is not None:
            raise self._pending_error("accept or reject the waiting commit first")
        return {"session": self.sid, **self._assembly().variants().preview(args, actor)}

    def variants_pick(self, args: Mapping[str, Any], actor: str, login: str | None = None) -> JsonDict:
        """A person's pick: all moves of one variant as one transaction with the HARD gate."""
        self._require_board()
        if self._pending is not None:
            raise self._pending_error("accept or reject the waiting commit first")
        return {"session": self.sid, **self._assembly().variants().pick(args, actor, login)}

    # ------------------------------------------------------------------ placement colour map

    def _map_evaluator_for(self, placement: Placement) -> Evaluator:
        """The colour map's evaluator for ``placement`` (copper rules left out), one cached entry."""
        assert self._read is not None and self._ruleset is not None
        h = self._state_hash(placement)
        if self._map_ev is None or self._map_ev[0] != h:
            with LINT_LOCK:
                ev = map_evaluator(
                    self._read.static,
                    placement,
                    self._read.routing,
                    self._lint_intent,
                    self._fab_doc,
                    self._ruleset,
                    self._facts,
                )
            self._map_ev = (h, ev)
        return self._map_ev[1]

    def _map_job_start(
        self,
        key: str,
        placement: Placement,
        req: MapRequest,
        state_hash: str,
        box: tuple[int, int, int, int] | None,
        extra: JsonDict,
    ) -> JsonDict:
        """Worker thread: start the background job for a large colour map and answer with its id. The job
        builds its own evaluator, so the worker (and the small synchronous maps) keep running. A running job
        for the same request is reused; a running job for another one is cancelled."""
        assert self._read is not None and self._ruleset is not None
        running = self._map_job
        if running is not None and running[1].status in ("queued", "running"):
            if running[0] == key:
                return {"session": self.sid, "job": running[1].id, "status": running[1].status}
            self._cancel_map_job(running[1])
        job = self._jobs.new("map", self.sid, actor="human:ui", cells=int(req.predict_cells or 0))
        started = time.monotonic()
        job.progress = lambda: {
            "cells": int(req.predict_cells or 0),
            "elapsed_s": int(time.monotonic() - started),
        }
        self._jobs.update(job, "running")
        self._map_job = (key, job)
        self._emit("job", job=job.id, kind="map", status="running")
        threading.Thread(
            target=self._map_job_run,
            args=(
                job,
                key,
                req,
                state_hash,
                box,
                extra,
                (
                    self._read.static,
                    placement,
                    self._read.routing,
                    self._lint_intent,
                    self._fab_doc,
                    self._ruleset,
                    self._facts,
                ),
            ),
            daemon=True,
            name=f"copperlint-map-{job.id}",
        ).start()
        return {"session": self.sid, "job": job.id, "status": "running"}

    def _cancel_map_job(self, job: Job) -> None:
        """Mark a map job cancelled at once. The engine cannot be interrupted, so its thread runs on and its
        answer is dropped."""
        job.cancel.set()
        if job.status in ("queued", "running"):
            self._jobs.update(job, "cancelled", result={"cancelled": True})
            self._emit("job", job=job.id, kind="map", status="cancelled")

    def _map_job_run(
        self,
        job: Job,
        key: str,
        req: MapRequest,
        state_hash: str,
        box: tuple[int, int, int, int] | None,
        extra: JsonDict,
        inputs: tuple[Any, ...],
    ) -> None:
        try:
            with LINT_LOCK:
                ev = map_evaluator(*inputs)
            pm = placement_map(ev, req, state_hash=state_hash, outline_box=box, locked=False)
            out: JsonDict = {"session": self.sid, **pm.body(), **extra}
            if not job.cancel.is_set():
                self._map_cache = (key, out)
                self._jobs.update(job, "done", result=out)
        except ValueError as exc:
            if not job.cancel.is_set():
                self._jobs.update(job, "failed", error={"code": "invalid_arguments", "message": str(exc)})
        except Exception as exc:  # noqa: BLE001 - the job must end
            _log.exception("colour map job failed in session %s", self.sid)
            if not job.cancel.is_set():
                self._jobs.update(job, "failed", error={"code": "internal", "message": str(exc)})
        finally:
            self._emit("job", job=job.id, kind="map", status=self._jobs.get(job.id).status)

    def placement_map(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """Where one part could go: the colour map of the lint-key change for each grid point around it.
        Read only. With ``cluster`` and ``actions`` (a person's hand draft) the map is for the board with the
        draft applied (previewed, never legalised); without them, for the board now. Synchronous up to the
        default cell count; a window request for more answers ``{job, status}`` and runs as a ``map`` job
        whose result is the map."""
        self._require_board()
        cid, actions = args.get("cluster"), args.get("actions")
        if (cid is None) != (actions is None):
            raise ServiceError("invalid_arguments", "cluster and actions go together")
        scope: frozenset[str] = frozenset()
        if cid is not None:
            self._person_only(actor)
            if self.mode == "report":
                raise ServiceError("read_only", "report sessions are read only")
            scope = self._assembly().hand_scope(str(cid), list(actions or ()))
        token = args.get("ref") if args.get("ref") is not None else args.get("id")
        if not isinstance(token, str) or not token:
            raise ServiceError("invalid_arguments", "give ref or id")
        expected = args.get("expected_state_hash")

        def run() -> JsonDict:
            from copperlint.rules.tokens import resolve_token

            with self._errors():
                self._ensure_fresh()
            assert self._read is not None and self._live is not None
            current = str(self._report["body"]["state_hash"])
            if expected is not None and expected != current:
                raise ServiceError(
                    "stale_state",
                    "the board changed since that state",
                    details={"current_state_hash": current},
                )
            static = self._read.static
            draft_hash: str | None = None
            if cid is not None:
                prep = self._prepare(
                    list(actions or ()), expected, False, fresh=False, preview=True, release_keys=scope
                )
                placement, state_hash = prep.final, str(prep.after["body"]["state_hash"])
                draft_hash = state_hash
            else:
                placement, state_hash = self._placement_of(self._live), current
            row = resolve_token(static, self._intent_doc, token)
            if row is None:
                raise ServiceError("unknown_component", f"there is no single part {token} on the board")
            fp = static.footprints[row]
            if row in frozen_rows(static, placement, self._lint_intent):
                raise ServiceError(
                    "locked", f"{fp.ref} is locked, so it has no map", details={"refs": [fp.ref]}
                )
            pitch = args.get("pitch_nm", 500_000)
            if pitch not in MAP_PITCHES_NM:
                raise ServiceError("invalid_arguments", f"pitch_nm must be one of {list(MAP_PITCHES_NM)}")
            centre = args.get("centre_nm")
            ox, oy = static.origin
            pts = placement.outline.outer.pts
            box = (
                (
                    int(pts[:, 0].min()) + ox,
                    int(pts[:, 1].min()) + oy,
                    int(pts[:, 0].max()) + ox,
                    int(pts[:, 1].max()) + oy,
                )
                if len(pts)
                else None
            )
            session_held = self._session.held() if self._session is not None else frozenset()
            held = fp.fp_uuid in session_held and fp.key not in scope
            # only a window login may ask for more than the default share of the grid
            predict = int(args.get("predict_cells", _MAP_PREDICT_CELLS))
            if is_agent(actor):
                predict = min(predict, _MAP_PREDICT_CELLS)
            try:
                req = MapRequest(
                    row=row,
                    rot=None if args.get("rot_mdeg") is None else int(args["rot_mdeg"]),
                    pitch_nm=int(pitch),
                    radius_nm=int(args.get("radius_nm", 8_000_000)),
                    centre_nm=None if centre is None else (int(centre[0]), int(centre[1])),
                    exact_cells=int(args.get("exact_cells", 8)),
                    predict_cells=predict,
                    max_cells=int(args.get("max_cells", 4_225)),
                )
                key = f"{self._state_hash(placement)}|{draft_hash}|{held}|{req!r}"
                if self._map_cache is not None and self._map_cache[0] == key:
                    return {**self._map_cache[1], "session": self.sid}
                extra: JsonDict = {}
                if draft_hash is not None:
                    extra["draft_hash"] = draft_hash
                if held:
                    extra["held"] = True
                if predict > _MAP_PREDICT_CELLS:  # a large window map is a job (about 30 s cold at full size)
                    return self._map_job_start(key, placement, req, state_hash, box, extra)
                ev = self._map_evaluator_for(placement)
                pm = placement_map(ev, req, state_hash=state_hash, outline_box=box, locked=False)
            except ValueError as exc:
                raise ServiceError("invalid_arguments", str(exc)) from exc
            out: JsonDict = {"session": self.sid, **pm.body(), **extra}
            self._map_cache = (key, out)
            return out

        return self._call(run, AGENT_PRIORITY if is_agent(actor) else HUMAN_PRIORITY)

    def _assembly_doc_or_none(self) -> JsonDict | None:
        """The parsed plan file for the flow; a missing or broken file counts as no plan."""
        if self.assembly_plan_path() is None:
            return None
        try:
            return self._assembly().plan_doc()
        except ServiceError:
            return None

    def assembly_step(
        self, args: Mapping[str, Any], actor: str, source: str | None = None,
        on_step: Callable[[], None] | None = None, should_yield: Callable[[], bool] | None = None,
    ) -> JsonDict:  # fmt: skip
        self._require_board()
        if self._pending is not None:  # the person too: the plan does not yet show the waiting step
            raise self._pending_error("accept or reject the waiting commit first")
        self._asm_notes[actor] = args.get("note")
        return {"session": self.sid, **self._assembly().step(args, actor, source, on_step, should_yield)}

    def assembly_step_apply(
        self, preview_id: str, expected_state_hash: str, actor: str, source: str | None, login: str | None
    ) -> JsonDict:
        self._require_board()
        if self._pending is not None:
            raise self._pending_error("accept or reject the waiting commit first")
        out = self._assembly().step_apply(preview_id, expected_state_hash, actor, source, login)
        return {"session": self.sid, **out}

    # ------------------------------------------------------------------ hand placement (a person's)

    @staticmethod
    def _person_only(actor: str) -> None:
        if is_agent(actor):
            raise ServiceError(
                "person_only", "a person places a hand group in the window; agents cannot", http_status=403
            )

    def hand_preview(
        self, cid: str, actions: Sequence[Mapping[str, Any]], expected_state_hash: str | None, actor: str
    ) -> JsonDict:
        """What a person's draft for hand root ``cid`` would do: the preview view of the actions (never
        auto-legalised), the group's local lint and the findings that touch it. Nothing is written."""
        self._person_only(actor)
        self._require_board()
        asm = self._assembly()
        held = asm.hand_scope(cid, actions)

        def run() -> JsonDict:
            if self.mode == "report":
                raise ServiceError("read_only", "report sessions are read only")
            prep = self._prepare(
                actions, expected_state_hash, False, fresh=False, preview=True, release_keys=held
            )
            return self._preview_view(prep)

        out = self._call(run, HUMAN_PRIORITY)
        return {"session": self.sid, **out, **asm.hand_local(cid)}

    def hand_apply(
        self,
        cid: str,
        actions: Sequence[Mapping[str, Any]],
        expected_state_hash: str | None,
        actor: str,
        login: str | None = None,
    ) -> JsonDict:
        """Apply a person's draft for hand root ``cid`` as one undoable step. It is previewed first: a HARD
        rise is refused (``would_raise_hard``, nothing written). Moved members join the session holds."""
        self._person_only(actor)
        self._require_board()
        asm = self._assembly()
        held = asm.hand_scope(cid, actions)

        def run(expected: str | None) -> JsonDict:
            self._check_write(actor)
            was = (self._live, self._report.get("body"))
            out = self._apply(actions, f"hand {cid}", expected, False, actor, False, None, hand=held)
            if out.get("applied"):
                self._note_person_move("hand", actor, *was)
            return out

        # never queued: a retry would skip the state check and the scope guard, so a busy KiCad is refused
        out = self._call(lambda: run(expected_state_hash), HUMAN_PRIORITY)
        if out.get("applied") and out.get("step", {}).get("moved_refs"):
            try:
                out["hand"] = asm.hand_applied(cid, login, actor)
            except ServiceError as exc:  # the board is changed; only the plan record is missing
                out["hand"] = {"recorded": False, "code": exc.code}
        return {"session": self.sid, **out}

    def hand_done(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """A person marks a hand group placed. The plan is written first; only then do the holds change:
        ``person`` parts join the session holds, a ``person_inside`` group's holds end (listed in
        ``released``). A refused or stale Done changes no hold."""
        self._person_only(actor)
        self._require_board()
        asm = self._assembly()
        out = asm.hand_done(args, actor)
        hold, release = list(out.get("hold") or ()), list(out.get("release") or ())

        def run() -> None:
            assert self._session is not None and self._log is not None
            static = self._static

            def uuids_of(keys: Sequence[str]) -> list[str]:
                return [
                    static.footprints[r].fp_uuid for r in (static.index.get(k) for k in keys) if r is not None
                ]

            if hold:
                uuids = uuids_of(hold)
                self._session.session_held.update(uuids)
                self._held_on_purpose.update(uuids)
                self._log.append("hand_held", ids=uuids, actor=actor, cluster=str(args["cluster"]))
            if release:
                uuids = [
                    u for u in uuids_of(release) if u not in self._agent_locks
                ]  # an agent's lock is not the person's
                self._session.session_held.difference_update(uuids)
                self._held_on_purpose.difference_update(uuids)
                self._log.append("hand_released", ids=uuids, actor=actor, cluster=str(args["cluster"]))
            if hold or release:
                self._publish_snapshot()

        if hold or release:
            try:
                self._call(run, HUMAN_PRIORITY)
            except Exception:
                # the holds did not change: a done group with no holds would be movable, so reopen it
                try:
                    asm.hand_state({"cluster": args["cluster"], "to": "open"}, actor)
                except Exception:  # noqa: BLE001
                    _log.warning("hand done: holds failed and the group could not be reopened")
                raise
        return {"session": self.sid, **out}

    def hand_state(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """Reopen a done group, take an AI group over, or hand a group back to the AI. Holds stay."""
        self._person_only(actor)
        self._require_board()
        return {"session": self.sid, **self._assembly().hand_state(args, actor)}

    def hand_suggest(
        self, cid: str, mode: str, seed: int, may_move_mine: bool, expected_state_hash: str | None, actor: str
    ) -> str:
        """Start a placer job that proposes poses for the group's parts (a preview: nothing is applied)."""
        self._person_only(actor)
        self._require_board()
        if mode not in ("arrange", "tidy", "stage"):
            raise ServiceError("invalid_arguments", "mode must be arrange, tidy or stage")
        self._assembly().hand_scope(cid, None)  # raises hand_scope for a group that is not open
        if expected_state_hash is not None and expected_state_hash != self._report["body"]["state_hash"]:
            raise ServiceError(
                "stale_state", "the board changed since that state",
                details={"current_state_hash": self._report["body"]["state_hash"]},
            )  # fmt: skip
        job = self.run_placer(
            "scratch" if mode == "arrange" else "improve", seed, actor, scope={"cluster": cid},
            preview=True, hand_cluster=cid, may_move_mine=may_move_mine,
        )  # fmt: skip
        self._hand_previews[job] = cid
        return job

    def propose_assembly(
        self, args: Mapping[str, Any], actor: str, should_yield: Callable[[], bool] | None = None
    ) -> JsonDict:
        self._require_board()
        return {"session": self.sid, **self._assembly().propose(args, actor, should_yield)}

    def set_assembly_review(self, state: str, by: str, actor: str) -> JsonDict:
        self._require_board()
        return self._assembly().set_review(state, by, actor)

    def assembly_shapes(self, focus: str | None = None) -> JsonDict:
        return self._assembly().shapes(focus, "cli")

    def render_assembly_overlays(self, parts: Sequence[str], focus: str | None, actor: str) -> JsonDict:
        """Regions and staged bodies of the plan as overlay polygons, one step. Tracked apart from the lint
        markers, which never delete them."""
        from copperlint.bridge.kicad_ipc.port import OverlayPolygon

        want = {"regions": "region", "bodies": "body"}
        unknown = sorted(set(parts) - set(want))
        if unknown:  # slots are not drawn yet: say so instead of dropping them silently
            raise ServiceError(
                "invalid_arguments", f"parts must be from {', '.join(want)}; not drawn: {', '.join(unknown)}"
            )
        if not parts:
            raise ServiceError("invalid_arguments", f"parts is empty: name one or more of {', '.join(want)}")
        shapes = self._assembly().shapes(focus, actor)["shapes"]
        kinds = {want[p] for p in parts}

        def run() -> JsonDict:
            self._check_write(actor)
            assert self._bridge is not None
            if self._bridge.overlay_layer is None:
                raise ServiceError("overlay_layer_not_set", "no overlay layer chosen",
                                   hint="pick an overlay layer in the copperlint window")  # fmt: skip
            old = tuple(self._asm_overlays)
            specs = tuple(
                OverlayPolygon(tuple((mm_to_nm(x), mm_to_nm(y)) for x, y in sh["points_mm"]), MARKER_WIDTH_NM)
                for sh in shapes
                if sh["kind"] in kinds
            )
            result, _tx, _outcome = self._run_step(
                Step(create=specs, delete=old, message="copperlint: assembly overlays"),
                actor,
                "assembly overlays",
            )
            self._asm_overlays = {c.uuid for c in result.created}
            self._publish_snapshot()
            return {"session": self.sid, "created": len(result.created), "deleted": len(result.deleted)}

        return self._call(run, AGENT_PRIORITY if is_agent(actor) else HUMAN_PRIORITY)

    def clear_assembly_overlays(self, actor: str) -> JsonDict:
        def run() -> JsonDict:
            self._check_write(actor)
            ids = tuple(self._asm_overlays)
            result, _tx, _outcome = self._run_step(
                Step(delete=ids, message="copperlint: clear assembly overlays"),
                actor,
                "clear assembly overlays",
            )
            self._asm_overlays = set()
            self._publish_snapshot()
            return {"session": self.sid, "deleted": len(result.deleted), "missing": len(result.missing)}

        return self._call(run, AGENT_PRIORITY if is_agent(actor) else HUMAN_PRIORITY)

    def export_copy(self, dest: Path | None) -> JsonDict:
        def run() -> JsonDict:
            if self.mode != "offline":
                raise ServiceError("unavailable", "export is for offline sessions; use KiCad's own save")
            assert self._bridge is not None and self._board_path is not None and self._read is not None
            src = self._board_path
            if dest is None:
                base = src.parent / "copperlint-out" / _utc_now().strftime("%Y%m%d-%H%M%S")
                target, k = base, 2
                while target.exists():
                    target = base.with_name(f"{base.name}-{k}")
                    k += 1
            else:
                target = Path(dest)
            if os.path.normcase(os.path.realpath(target)) == os.path.normcase(os.path.realpath(src.parent)):
                raise ServiceError("unsafe_path", "exports never go into the board's own folder")
            if target.exists() and (not target.is_dir() or any(target.iterdir())):
                raise ServiceError("unsafe_path", f"{target} must be empty or absent")
            out = target / src.name
            with self._errors():
                out.parent.mkdir(parents=True, exist_ok=True)
                self._bridge.save_copy(str(out.resolve()))
            moved = self._moved_since_file()
            assert self._log is not None
            self._log.append("export", path=str(out), moved=moved)
            return {"path": str(out), "moved_refs": moved}

        return self._call(run, HUMAN_PRIORITY)

    def _moved_since_file(self) -> list[str]:
        from copperlint.io.kicad_file.writer import file_poses

        assert self._live is not None and self._backend is not None
        original = file_poses(getattr(self._backend, "original_text", self._text))
        out = [
            p.ref
            for p in self._live.poses
            if p.uuid in original
            and (original[p.uuid].x, original[p.uuid].y, original[p.uuid].rot) != (p.x, p.y, p.rot)
        ]
        return sorted(out, key=natural_key)

    def reload(self, discard: bool) -> JsonDict:
        def run() -> JsonDict:
            if self.mode != "offline":
                raise ServiceError("unavailable", "reload is for offline sessions")
            if not discard:
                raise ServiceError(
                    "invalid_arguments", "reload discards session moves; confirm with discard: true"
                )
            assert self._log is not None and self._backend_factory is not None
            if self._session is not None and self._session.open_transaction is not None:
                raise ServiceError(
                    "transaction_open",
                    "commit or roll back the open transaction first",
                    details={"owner": self._tx_owner},
                )
            layer = self._bridge.overlay_layer if self._bridge is not None else None
            self._backend = self._backend_factory()
            self._bridge = self._make_bridge(self._backend)
            if layer is not None:
                try:
                    self._bridge.set_overlay_layer(layer)
                except Refused:
                    pass
            self._session = Session(self._bridge, self._log, self._hard_count)
            self._reports.clear()
            self._read_static()
            self._session.reset_known()
            self._log.append("reload", discard=True)
            assert self._board_path is not None
            self._board_sig = _file_sig(self._board_path)
            self._base_file_changed = False
            self._update_current(self._session.live(), source="human")
            return self._snap_info

        return self._call(run, HUMAN_PRIORITY)

    # ================================================================== agents and checkpoints

    def pause_agents(self) -> JsonDict:
        def run() -> JsonDict:
            self._paused = True
            if self._log is not None:
                self._log.append("agents_paused")
            self._emit("agents", paused=True, escalated=self._escalated)
            self._publish_snapshot()
            return self._snap_info

        return self._call(run, HUMAN_PRIORITY)

    def resume_agents(self) -> JsonDict:
        def run() -> JsonDict:
            self._paused = False
            self._escalated = False
            self._esc.clear()
            self._limit_steps.clear()
            self._limit_since.clear()
            self._limit_stall.clear()
            self._limits_hit.clear()
            if self._log is not None:
                self._log.append("agents_resumed")
            self._emit("agents", paused=False, escalated=False)
            self._publish_snapshot()
            return self._snap_info

        return self._call(run, HUMAN_PRIORITY)

    def request_checkpoint(self, kind: str, message: str, actor: str) -> str:
        job = self._jobs.new("checkpoint", self.sid, request=kind, message=message, actor=actor)
        self._jobs.update(job, "running")
        self._emit("checkpoint_request", job=job.id, kind=kind, message=message, actor=actor)
        return job.id

    def decide_checkpoint(self, job: str, decision: str, note: str | None) -> JsonDict:
        found = self._jobs.get(job)
        if found.kind != "checkpoint" or found.session != self.sid:
            raise ServiceError(
                "not_found", f"{job} is not a checkpoint request of this session", http_status=404
            )
        if decision not in ("approve", "reject"):
            raise ServiceError("invalid_arguments", "decision must be approve or reject")
        result: JsonDict = {"decision": decision, "by": "human"}
        if note:
            result["note"] = note
        self._jobs.update(found, "done", result=result)
        self._emit("job", job=job, kind="checkpoint", status="done")
        return found.view()

    # ================================================================== watcher

    def _next_due(self) -> float:
        times = [self._next_poll, self._next_file]
        if self.mode == "live" and self._opts.copper_poll:
            times.append(self._next_copper)
        if self._overlay_due is not None:
            times.append(self._overlay_due)
        if self._ui_visible and self.mode == "live":
            times.append(self._next_sel)
        if self._connection in ("disconnected", "reconnecting"):
            times = [self._next_reconnect]
        if self._queued:
            times.append(min(q.next_try for q in self._queued.values()))
        return min(times)

    def _tick(self) -> None:
        if self.mode == "report" or self._bridge is None or self._session is None:
            return
        now = self._clock()
        if self._connection in ("disconnected", "reconnecting"):
            if now >= self._next_reconnect:
                self._try_reattach()
            return
        if self._queued:
            self._retry_queued(now)
        if now >= self._next_poll:
            self._poll(now)
        if self.mode == "live" and self._opts.copper_poll and now >= self._next_copper:
            self._poll_copper(now)
        if self._overlay_due is not None and now >= self._overlay_due:
            self._auto_refresh_overlays(now)
        if self._ui_visible and self.mode == "live" and now >= self._next_sel:
            self._poll_selection(now)
        if self.mode == "live" and now >= self._next_schematic and self._copper_watched(now):
            self._refresh_schematic()
        if now >= self._next_file:
            self._watch_files(now)
        tx = self._session.open_transaction
        idle = tx is not None and tx.state is TxState.OPEN  # a commit that waits has no timeout
        if tx is not None and idle and now - self._tx_last > self._opts.txn_idle_commit_s:
            if self._log is not None:
                self._log.append("txn_idle_commit", txn=tx.id)
            try:
                with self._errors():
                    self._commit_tx(tx, self._tx_owner or "cli")
            except ServiceError:
                pass
        if self.mode == "live" and now < self._active_until and now >= self._next_static:
            self._next_static = now + max(self._opts.static_min_s, 20.0 * self._static_read_s)
            try:
                self._read_static()
            except (ServiceError, BusyTimeout, Disconnected):
                pass

    def _poll(self, now: float) -> None:
        assert self._bridge is not None
        t0 = self._clock()
        try:
            with self._bridge.using_retry(NO_RETRY):
                boxes = self._read_boxes()
                if (
                    boxes is not None
                    and not self._debounce.pending
                    and not self._box_watch.full_needed(boxes, self._clock())
                ):
                    self.stats["box_polls"] += 1
                    self.stats["polls"] += 1
                    self._busy_backoff.reset()
                    if self._connection == "busy":  # the boxes answered: KiCad is free again
                        self._emit("busy", busy=False, operation="poll")
                        self._set_connection("connected" if self.mode == "live" else "offline")
                    self._next_poll = self._clock() + self._box_interval
                    return
                poses = self._bridge.placements()
        except (KiCadBusy, BusyTimeout):
            if self._connection != "busy":
                self._emit("busy", busy=True, operation="poll")
            self._set_connection("busy")
            self._next_poll = now + self._busy_backoff.next()
            return
        except Disconnected:
            self._on_disconnect()
            return
        self.stats["polls"] += 1
        self._busy_backoff.reset()
        if self._connection == "busy":
            self._emit("busy", busy=False, operation="poll")
            self._set_connection("connected" if self.mode == "live" else "offline")
        read_s = self._clock() - t0
        self._box_watch.full_done(boxes, self._clock())
        self._box_interval = placement_interval(read_s, self._opts.poll_min_s, self._opts.poll_max_s)
        live = LiveState.of(poses)
        act = self._debounce.observe(live.hash, self._clock())
        base = placement_interval(read_s, self._opts.poll_min_s, self._opts.poll_max_s)
        self._next_poll = self._clock() + self._debounce.next_poll(base)
        if act is not None:
            self._on_board_changed(live)

    # ------------------------------------------------------------------ copper, outline and net changes

    def _copper_watched(self, now: float) -> bool:
        """The copper poll runs only while someone looks (window visible) or an agent works, like the static
        re-read: nobody needs a fresh lint of a board nobody is using."""
        return self._ui_visible or now < self._active_until

    def _poll_copper(self, now: float) -> None:
        """Second-stage change signal: tracks, vias, zones, outline and nets, which footprint boxes cannot
        see. Never reads while KiCad is busy (a drag or a dialog); the wait grows with the read's cost."""
        assert self._bridge is not None
        if not self._copper_watched(now) or self._queued or self._session is None:
            self._next_copper = now + self._opts.copper_min_s
            return
        busy_tx = self._session.open_transaction is not None and self._waiting() is None
        if self._connection != "connected" or busy_tx:
            self._next_copper = now + self._copper_busy.next()
            return
        t0 = self._clock()
        try:
            with self._bridge.using_retry(NO_RETRY):
                sig = self._bridge.copper_signature()
        except (KiCadBusy, BusyTimeout):
            self._next_copper = now + self._copper_busy.next()
            return
        except Disconnected:
            self._on_disconnect()
            return
        except BridgeError:
            self._next_copper = now + self._opts.copper_max_s  # the backend cannot give a signature
            return
        cost = self._clock() - t0
        self.copper_last_ms = round(cost * 1000.0, 3)
        self.stats["copper_polls"] += 1
        self._copper_busy.reset()
        base = min(
            self._opts.copper_max_s, max(self._opts.copper_min_s, self._opts.copper_cost_factor * cost)
        )
        act = self._copper_deb.observe(sig.digest, self._clock())
        self._next_copper = self._clock() + self._copper_deb.next_poll(base)
        if act is None and self._copper_retry == sig.digest and not self._copper_deb.pending:
            act = sig.digest  # the last attempt at this change failed: try again
        if act is not None:
            self._on_copper_changed(sig)

    def _on_copper_changed(self, sig: CopperSignature) -> None:
        """A settled change to tracks, vias, zones, the outline or nets: read the board model again and
        lint. The score shown meanwhile is the old one, marked provisional."""
        assert self._session is not None
        self.stats["copper_changes"] += 1
        counts = {k: n for k, n in sig.counts}
        self._emit("copper_changed", counts=counts)
        if self._log is not None:
            self._log.append("copper_changed", digest=sig.digest, counts=counts)
        if self._report:
            body = self._report["body"]
            self._emit(
                "state",
                state_hash=body["state_hash"],
                placement_hash=self._live.hash if self._live is not None else "",
                score=score_view(body["summary"]),
                source="user",
                exact=False,
            )
        try:
            self._read_static()
            self._update_current(self._live or self._session.live(), source="user")
        except (ServiceError, BusyTimeout, KiCadBusy, Disconnected, BridgeError):
            self._copper_retry = sig.digest
            self._copper_deb.reset("")  # observe the same digest as a new change on the next poll
            return
        self._copper_retry = None
        body = self._report["body"]
        self._emit(  # ends the provisional mark even when the findings came out the same
            "state",
            state_hash=body["state_hash"],
            placement_hash=self._live.hash if self._live is not None else "",
            score=score_view(body["summary"]),
            source="user",
            exact=True,
        )
        self._schedule_overlay_refresh()

    # ------------------------------------------------------------------ overlays after the user's edits

    def set_overlay_auto(self, on: bool) -> JsonDict:
        def run() -> JsonDict:
            self._overlay_auto = bool(on)
            if not on:
                self._overlay_due = None
            if self._log is not None:
                self._log.append("overlay_auto", on=bool(on))
            self._publish_snapshot()
            self._emit("overlays", **self._overlay_view())
            return self._snap_info

        return self._call(run, HUMAN_PRIORITY)

    def _schedule_overlay_refresh(self) -> None:
        """After a user change settled: redraw the overlays once the user has been quiet for
        ``overlay_edit_settle_s``, and never more often than every ``overlay_edit_min_gap_s``."""
        if not (self._overlay_auto and self._overlay_shown) or self.mode != "live":
            return
        now = self._clock()
        due = max(
            now + self._opts.overlay_edit_settle_s,
            self._overlay_last_auto + self._opts.overlay_edit_min_gap_s,
        )
        self._overlay_due = due

    def _auto_refresh_overlays(self, now: float) -> None:
        assert self._session is not None
        if not (self._overlay_auto and self._overlay_shown) or self._bridge is None:
            self._overlay_due = None
            return
        if (
            self._connection != "connected"
            or self._session.open_transaction is not None
            or self._debounce.pending
            or self._copper_deb.pending
            or self._bridge.overlay_layer is None
        ):
            self._overlay_due = now + self._opts.overlay_edit_settle_s
            return
        self._overlay_due = None
        self._overlay_last_auto = now
        try:
            self.render_overlays({}, "human:auto-overlays")
        except ServiceError as exc:
            if self._log is not None:
                self._log.append("overlay_auto_failed", code=exc.code)
            return
        self.stats["overlay_auto_refreshes"] += 1

    def _read_boxes(self) -> dict[str, tuple[int, int, int, int]] | None:
        """Bounding boxes of the known footprints, or None when the backend cannot give them."""
        assert self._bridge is not None
        uuids = sorted(fp.fp_uuid for fp in self._static.footprints)
        try:
            return self._bridge.footprint_boxes(uuids)
        except BridgeError as exc:
            if isinstance(exc, (KiCadBusy, BusyTimeout, Disconnected)):
                raise
            return None

    def _on_board_changed(self, live: LiveState) -> None:
        """A settled change made outside copperlint: sync (revert or user edits), then re-lint."""
        assert self._session is not None
        uuids = {p.uuid for p in live.poses}
        if uuids != {fp.fp_uuid for fp in self._static.footprints}:
            self._maybe_reread_for_uuids(uuids)
        before = self._live
        before_body = self._report.get("body") if self._report else None
        held_before = self._session.held()
        rep = self._session.sync()
        if rep.revert_to is not None:
            self._on_revert(rep.revert_to)
        elif rep.user_moved:
            newly = [] if rep.bulk else [u for u in rep.user_moved if u not in held_before]
            self._emit(
                "user_changes",
                moved_refs=self._refs_of(rep.user_moved),
                newly_held_refs=self._refs_of(newly),
                **({"bulk": True} if rep.bulk else {}),
            )
        current = self._session.known or live
        self._update_current(
            current, source="revert" if rep.revert_to is not None else "user", provisional_from=before
        )
        if rep.user_moved and not rep.bulk and rep.revert_to is None:
            self._note_person_move("kicad", "human", before, before_body)
        self._schedule_overlay_refresh()

    def _note_person_move(
        self, via: str, actor: str, before: LiveState | None, before_body: Mapping[str, Any] | None
    ) -> None:
        """A person's move (seen by sync, or the Hand tab's Apply) and the findings near it, one log line;
        nothing when none are near. Local only: read back by ``corrections``."""
        live = self._live
        if self._log is None or before is None or before_body is None or live is None or not self._report:
            return
        try:
            old, new = before.by_uuid(), live.by_uuid()
            keys = {fp.fp_uuid: fp.key for fp in self._static.footprints}
            refs = {fp.fp_uuid: fp.ref for fp in self._static.footprints}
            moved: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {}
            for u, a in old.items():
                b = new.get(u)
                if b is not None and u in keys and (a.x, a.y, a.rot, a.side) != (b.x, b.y, b.rot, b.side):
                    moved[keys[u]] = ((a.x, a.y), (b.x, b.y))
            if not moved:
                return
            found, truncated = corrections.findings_near(before_body, self._report["body"], moved)
            if not found:
                return
            by_key = {keys[u]: refs[u] for u in keys}
            self._log.append(
                "person_move",
                via=via,
                actor=actor,
                ids=sorted(moved),
                refs=sorted((by_key[k] for k in moved), key=natural_key),
                hash_before=before_body.get("state_hash"),
                hash_after=self._report["body"]["state_hash"],
                findings=found,
                truncated=truncated,
            )
        except Exception:  # noqa: BLE001  # a capture aid: never breaks the sync it rides on
            _log.warning("person move: not recorded", exc_info=True)

    def corrections(self, files: int = 50, limit: int = 500) -> JsonDict:
        """This board's correction rows, newest first, and the per-rule counts, from the newest ``files``
        session logs of this board. Bad lines are skipped."""
        if self._log is None:
            raise ServiceError("unavailable", "no session log")
        paths = sorted(self._log.path.parent.glob("*.jsonl"), key=lambda p: p.stem)[-files:]
        read: list[tuple[str, list[dict[str, Any]]]] = []
        for path in paths:
            recs: list[dict[str, Any]] = []
            try:
                with open(path, encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(rec, dict):
                            recs.append(rec)
            except OSError:
                continue
            read.append((path.stem, recs))
        found, near = corrections.scan(read)
        return {
            "rows": found[:limit],
            "by_rule": corrections.by_rule(found, near),
            "files": len(read),
            "truncated": len(found) > limit,
        }

    def _on_revert(self, cp: Checkpoint) -> None:
        assert self._session is not None
        tx = self._session.mark_reverted(cp)
        notice = {"checkpoint": cp.id, "label": cp.label}
        owners = {a for c, a in self._cp_actor.items() if c > cp.id and is_agent(a)}
        if self._pending is not None:
            # the transaction may already be marked reverted by its own sync: close the waiting commit here
            if self._log is not None:
                self._log.append("txn_pending_reverted", txn=self._pending["txn"], checkpoint=cp.id)
            if tx is None:
                self._emit("txn", id=self._pending["txn"], owner=self._tx_owner, state="reverted")
                self._tx_owner = None
            owners.add(self._pending["owner"])
            txn, self._pending = self._pending["txn"], None
            self._settle(txn, False)
        if tx is not None and self._tx_owner is not None:
            owners.add(self._tx_owner) if is_agent(self._tx_owner) else None
            self._emit("txn", id=tx.id, owner=self._tx_owner, state="reverted")
            self._tx_owner = None
        for actor in owners:
            self._revert_notices[actor] = notice
        self._emit("revert_detected", checkpoint=cp.id, label=cp.label)

    def _read_schematic(self) -> None:
        """Ask whether a schematic is open in the board's KiCad; a busy or lost KiCad keeps the answer."""
        assert self._bridge is not None
        self._next_schematic = self._clock() + kicad_link.SCHEMATIC_EVERY_S
        try:
            self._schematic_open = self._bridge.schematic_open()
        except (KiCadBusy, BusyTimeout, Disconnected):
            return
        except BridgeError:
            self._schematic_open = None

    def _refresh_schematic(self) -> None:
        """``_read_schematic``, and tell the windows when the answer changed."""
        before = self._schematic_open
        self._read_schematic()
        if self._schematic_open != before:
            self._publish_snapshot()
            self._emit("connection", state=self._connection, schematic_open=self._schematic_open)

    def _poll_selection(self, now: float) -> None:
        assert self._bridge is not None
        self._next_sel = now + self._opts.poll_selection_s
        try:
            sel = tuple(self._bridge.selection())
        except (KiCadBusy, BusyTimeout, Disconnected):
            return
        if sel != self._selection:
            self._selection = sel
            origin = (
                "ui"
                if kicad_link.is_echo(sel, self._select_echo, now, kicad_link.sheet_of(self._static))
                else "kicad"
            )
            keys = {fp.fp_uuid: fp.key for fp in self._static.footprints}
            self._emit("selection", ids=[keys.get(u, u) for u in sel], refs=self._refs_of(sel), origin=origin)

    def _watch_files(self, now: float) -> None:
        self._next_file = now + self._opts.file_poll_s
        if self.mode == "offline" and self._board_path is not None:
            sig = _file_sig(self._board_path)
            if sig != self._board_sig:
                self._board_sig = sig
                self._base_file_changed = True
                self._emit("file_changed", path_kind="board")
                self._publish_snapshot()
        if self._intent_path is None and self._board_path is not None and self.mode != "report":
            default = self._board_path.parent / "copperlint" / "design_intent.yaml"
            if default.is_file():
                self._intent_path = default  # created after the session started: adopt it
        if self._intent_path is not None:
            sig = _file_sig(self._intent_path)
            if sig != self._intent_sig and not self.intent_reload_deferred():
                self._intent_sig = sig
                self._reload_intent()

    def _reload_intent(self) -> None:
        """The intent file changed on disk: read it again, re-lint, tell the viewers."""
        try:
            self._load_documents()
        except ServiceError as exc:
            if self._log is not None:
                self._log.append("intent_invalid", message=exc.message)
            return
        self._reports.clear()
        assert self._read is not None
        self._facts_key = None
        self._read_static()
        self._emit("file_changed", path_kind="intent")
        if self._live is not None:
            self._update_current(self._live, source="human")

    def planner_inputs(self) -> PlannerInputs:
        self._require_board()

        def run() -> PlannerInputs:
            assert self._read is not None
            path = self._intent_path
            if path is None and self._board_path is not None:
                path = self._board_path.parent / "copperlint" / "design_intent.yaml"
            body = self._report.get("body", {}) if self._report else {}
            return PlannerInputs(
                static=self._read.static,
                board_text=self._text,
                board_path=self._board_path,
                intent_doc=self._intent_doc,
                intent_path=path,
                facts=self._facts,
                report_body=body,
                state_hash=str(body.get("state_hash", "")),
                outline_box=self._outline_box(),
            )

        return self._call(run)

    def _outline_box(self) -> tuple[int, int, int, int] | None:
        assert self._read is not None
        pts = self._read.placement.outline.outer.pts
        if len(pts) == 0:
            return None
        return (int(pts[:, 0].min()), int(pts[:, 1].min()), int(pts[:, 0].max()), int(pts[:, 1].max()))

    def assembly_plan_doc(self) -> JsonDict | None:
        self._require_board()
        return self._assembly_doc_or_none()

    def assembly_held_rows(self) -> frozenset[int]:
        from copperlint.solver.actions import frozen_rows

        snap = self.assembly_snapshot()
        return frozenset(frozen_rows(snap.static, snap.placement, snap.intent)) | snap.frozen

    def intent_reload_deferred(self) -> bool:
        """True while a transaction is open or waits for a person: an intent file edited outside the daemon
        is read after it closes, so its HARD gate compares counts taken under one intent."""
        return self._session is not None and self._session.open_transaction is not None

    def refuse_open_transaction(self) -> None:
        """Raise ``transaction_open`` while a transaction is open or waits for a person: its HARD gate
        compares counts taken under one intent."""
        if self._session is not None and self._session.open_transaction is not None:
            raise ServiceError(
                "transaction_open",
                "commit or roll back the open transaction first",
                details={"owner": self._tx_owner},
            )

    def write_intent(self, write: Callable[[], JsonDict]) -> JsonDict:
        def run() -> JsonDict:
            self.refuse_open_transaction()
            return write()

        return self._call(run, HUMAN_PRIORITY)

    def intent_written(self, path: Path) -> None:
        def run() -> None:
            if self._intent_path is None:
                self._intent_path = Path(path)
            self._intent_sig = _file_sig(self._intent_path)
            self._reload_intent()

        self._call(run)

    def note_person(self, event: str, **fields: Any) -> None:
        """One line in the session log for a person's action that was made outside this object."""

        def run() -> None:
            if self._log is not None:
                self._log.append(event, **fields)

        self._call(run)

    def _on_busy(self, event: BusyEvent) -> None:
        self._emit("busy", busy=event.busy, operation=event.operation)

    def _set_connection(self, state: str) -> None:
        if state != self._connection:
            self._connection = state
            self._emit("connection", state=state)
            if state in ("disconnected",):
                self._next_reconnect = self._clock() + self._reconnect.next()
            self._publish_snapshot()

    def _on_disconnect(self) -> None:
        assert self._session is not None
        if self._session.open_transaction is not None and self._waiting() is None:
            self._tx_interrupted = True
            if self._log is not None:
                self._log.append("txn_interrupted", txn=self._session.open_transaction.id)
            self._emit("txn", id=self._session.open_transaction.id, owner=self._tx_owner, state="interrupted")
        self._set_connection("disconnected")
        self._set_connection("reconnecting")
        self._next_reconnect = self._clock() + self._reconnect.next()

    def _try_reattach(self) -> None:
        assert self._session is not None and self._log is not None and self._backend_factory is not None
        self._next_reconnect = self._clock() + self._reconnect.next()
        try:
            backend = self._backend_factory()
            bridge = self._make_bridge(backend)
            from copperlint.bridge.kicad_ipc.port import ConnectionState

            if bridge.connection_state() not in (ConnectionState.CONNECTED, ConnectionState.BUSY):
                return
            path = bridge.board_path()
        except (Disconnected, BusyTimeout, KiCadBusy, ServiceError):
            return
        if (
            self._board_path is not None
            and path
            and os.path.normcase(path) != os.path.normcase(str(self._board_path))
        ):
            self._log.append("reattach_refused", reason="different board")
            return
        layer = self._bridge.overlay_layer if self._bridge is not None else None
        created = self._bridge.created_items() if self._bridge is not None else ()
        self._backend, self._bridge = backend, bridge
        self._session.bridge = bridge
        try:
            bridge.adopt_created(list(created) + list(SessionLog.created_items(self._log.path)))
            if layer is not None:
                try:
                    bridge.set_overlay_layer(layer)
                except Refused:
                    pass
            self._read_static()
            live = self._session.reset_known()
        except (Disconnected, BusyTimeout, ServiceError):
            return
        self._reconnect.reset()
        self._connection = "connected"
        self._log.append("reattached", hash=live.hash)
        self._emit("connection", state="connected")
        tx = self._session.open_transaction
        if tx is not None and tx.state is TxState.OPEN and self._tx_interrupted:
            try:
                with self._errors():
                    self._commit_tx(tx, self._tx_owner or "cli")
            except ServiceError:
                pass
            self._tx_interrupted = False
        self._update_current(live, source="user")

    # ================================================================== holds across runs

    def _restore_holds(self, log_dir: Path) -> None:
        assert self._session is not None and self._log is not None
        cutoff = time.time() - self._opts.hold_restore_s
        held: set[str] = set()
        pending: set[str] = set()
        for path in sorted(log_dir.glob("*.jsonl")):
            if path == self._log.path or path.stat().st_mtime < cutoff:
                continue
            try:
                for ev in SessionLog.read(path):
                    kind = ev.get("event")
                    if kind == "user_changes":
                        held.update(ev.get("newly_held", []))
                    elif kind in ("hold", "holds_restored"):
                        held.update(ev.get("ids", []))
                        if ev.get("source") == "bulk_change":
                            pending.clear()
                    elif kind == "hold_released":
                        held.difference_update(ev.get("ids", []))
                        if ev.get("all"):
                            pending.clear()
                    elif kind == "bulk_pending":
                        pending = set(ev.get("ids", []))
                    elif kind == "bulk_change_decided":
                        pending.clear()
            except (OSError, ValueError):
                continue
        known = {fp.fp_uuid for fp in self._static.footprints}
        restored = sorted(held & known)
        if restored:
            self._session.session_held.update(restored)
            self._log.append("holds_restored", ids=restored)
        self._session.restore_pending_bulk(sorted(pending & known))

    def _adopt_candidates(self, log_dir: Path) -> list[CreatedItem]:
        assert self._log is not None
        if self.mode != "live":
            return []
        out: list[CreatedItem] = []
        for path in sorted(log_dir.glob("*.jsonl")):
            if path == self._log.path:
                continue
            try:
                out.extend(SessionLog.created_items(path))
            except (OSError, ValueError, KeyError):
                continue
        return out

    # ================================================================== lifecycle

    def is_idle(self) -> bool:
        tx_open = self._session is not None and self._session.open_transaction is not None
        return not tx_open and not self._jobs.running(self.sid) and not self._queued

    def close(self) -> None:
        if self._closed:
            return
        svc = getattr(self, "_asm_service", None)
        if svc is not None:  # an assembly run stops before its next step; the step in hand ends whole
            svc.cancel()
            # a single step outside a job holds the lock: wait for it to end whole
            from copperlint.daemon.assembly import CLOSE_WAIT_S

            if svc.lock.acquire(timeout=CLOSE_WAIT_S):
                svc.lock.release()

        def run() -> None:
            if self._session is not None and self._log is not None:
                tx = self._session.open_transaction
                if tx is not None:
                    waited = tx.state is TxState.PENDING
                    if waited:
                        self._log.append("txn_pending_dropped", txn=tx.id)
                    try:
                        with self._errors():
                            owner = self._tx_owner or "cli"
                            if waited or self._must_hold(tx, owner):  # never commit without their yes
                                self._rolled_back(tx, owner, tx.rollback(reason="session_closed"))
                                self._log.append("close_rollback", txn=tx.id)
                            else:
                                outcome = self._commit_tx(tx, owner, force=True)
                                self._log.append("close_commit", txn=tx.id, committed=outcome.committed)
                    except ServiceError as exc:
                        self._log.append("txn_interrupted", txn=tx.id, reason=exc.code)
                for n in list(self._queued):
                    self._log.append("command_cancelled", command=n)
                    self._emit("command", n=n, status="cancelled")
                self._queued.clear()
                self._log.append("close")
            self._stopping = True
            raise _Stop

        try:
            self._call(run, HUMAN_PRIORITY)
        finally:
            self._closed = True
            if self._worker is not None:
                self._worker.join(timeout=15)


PREVIEW_KEEP_S: Final = 600.0
"""How long a preview waits for the person's Apply."""


@dataclass
class _PreviewRec:
    kind: str  # "place" or "step"
    at: float
    start: str
    actor: str
    payload: Any


def _reach_mm(fp: Any) -> float:
    """How far the part's courtyard (else its pads) reaches from its origin, in mm."""
    pts = [p.pts for p in (*fp.courtyard_mount, *fp.courtyard_opposite) if len(p.pts)]
    if pts:
        far = max(float(np.hypot(a[:, 0].astype(float), a[:, 1].astype(float)).max()) for a in pts)
    else:
        far = max((math.hypot(p.at[0], p.at[1]) for p in fp.pads), default=0.0)
    return round(far / 1e6, 3)


def _with_poses(base: Placement, poses: Mapping[int, tuple[int, int, int]]) -> Placement:
    x, y, rot = base.x.copy(), base.y.copy(), base.rot.copy()
    for i, (px, py, pr) in poses.items():
        x[i], y[i], rot[i] = px, py, pr
    return Placement(x=x, y=y, rot=rot, side=base.side, locked=base.locked, outline=base.outline)


def _txn_state(outcome: CommitOutcome | None) -> str:
    if outcome is None:
        return "open"
    if outcome.pending:
        return "pending"
    return "committed" if outcome.committed else "rolled_back"


def _priority(actor: str) -> int:
    return AGENT_PRIORITY if is_agent(actor) else HUMAN_PRIORITY


def _file_sig(path: Path | None) -> tuple[int, int] | None:
    if path is None:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _default_ruleset() -> RuleSet:
    from copperlint.pipeline import default_ruleset

    return default_ruleset()


# --------------------------------------------------------------------------- daemon entry point


def create_session(spec: Any, ctx: Any, *, backend_factory: BackendFactory | None = None) -> BoardSession:
    """``SessionFactory`` for the daemon (``service.SessionSpec``, ``service.SessionContext``).

    ``backend_factory`` replaces the KiCad backend of a live session (tests: a fake or ``ModelBackend``)."""
    opts = BoardOptions.from_config(ctx.config)
    if spec.project_exclusions is not None:
        opts = replace(opts, project_exclusions=bool(spec.project_exclusions))

    def emit(type_: str, data: JsonDict) -> None:
        ctx.emit(type_, **data)

    factory = backend_factory
    if spec.mode == "live" and factory is None:
        try:
            from copperlint.bridge.kicad_ipc.kipy_adapter import KipyBackend
        except ImportError as exc:
            raise ServiceError(
                "unavailable", "live mode needs the optional 'live' extra (kicad-python)"
            ) from exc

        socket, token = spec.kicad_socket, spec.kicad_token

        def kipy_factory() -> Backend:
            return KipyBackend(socket, token)

        factory = kipy_factory

    return BoardSession(
        ctx.sid,
        spec.mode,
        emit=emit,
        data_dir=ctx.paths.data_dir,
        tmp_dir=ctx.paths.tmp_dir,
        options=opts,
        backend_factory=factory,
        board_path=spec.board_path,
        intent_path=spec.intent_path,
        fab=spec.fab,
        report_path=spec.report_path,
        config=ctx.config,
        clock=ctx.clock,
    )
