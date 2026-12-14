"""Session transactions over the live bridge, plus the append-only session log.

* ``Session.begin`` takes a checkpoint (live placement, its hash and the HARD count).
* ``Transaction.step`` applies one ``Step`` = one KiCad commit = one undo entry.
* ``Transaction.commit`` re-counts HARD violations; if the count rose, the whole transaction is rolled
  back. ``rollback`` restores the checkpoint with one compensating commit: footprints copperlint moved
  go back (unless the user has touched or locked them since; those are reported, never forced), items
  created in the transaction are removed, items it deleted are re-created.
* Before every step and at commit the session syncs with the live board: a placement hash equal to an
  earlier checkpoint means the user undid copperlint's work (a revert, ``RevertDetected``); other
  footprints the user moved are held for the rest of the session (never moved by copperlint).

The scoring callback (``HardCounter``) is supplied by the caller; the rule engine lives elsewhere.
Standard library only, so the layer also runs in KiCad's plugin Python.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Final

from copperlint.bridge.kicad_ipc.port import (
    BridgePort,
    CreatedItem,
    CreateSpec,
    FootprintPose,
    FootprintTransform,
    OverlayCircle,
    OverlayPolygon,
    OverlaySegment,
    RuleAreaSpec,
    Side,
    Step,
    StepResult,
)

SESSION_SCHEMA: Final = "copperlint/session@0"


# --------------------------------------------------------------------------- hashing


def placement_hash(poses: Sequence[FootprintPose]) -> str:
    """``sha256:`` over the canonical JSON of (uuid, x, y, rot, side, locked), sorted by uuid."""
    rows = sorted([p.uuid, p.x, p.y, p.rot, int(p.side), p.locked] for p in poses)
    payload = json.dumps(rows, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class LiveState:
    poses: tuple[FootprintPose, ...]
    hash: str

    @staticmethod
    def of(poses: Sequence[FootprintPose]) -> LiveState:
        ordered = tuple(sorted(poses, key=lambda p: p.uuid))
        return LiveState(ordered, placement_hash(ordered))

    def by_uuid(self) -> dict[str, FootprintPose]:
        return {p.uuid: p for p in self.poses}


HardCounter = Callable[[LiveState], int]
"""Returns the number of HARD violations for a live state."""


@dataclass(frozen=True, slots=True)
class Checkpoint:
    id: int
    label: str
    state: LiveState
    hard: int | None = None
    intent: str | None = None
    """Hash of the intent in force when ``hard`` was counted."""


# --------------------------------------------------------------------------- session log


def _noted(note: str | None) -> dict[str, str]:
    """The log field of an agent's optional ``note``: absent, not empty, when none was given."""
    return {"note": note} if note else {}


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, FootprintPose):
        return {"uuid": obj.uuid, "ref": obj.ref, "x": obj.x, "y": obj.y, "rot": obj.rot,
                "side": int(obj.side), "locked": obj.locked}  # fmt: skip
    if isinstance(obj, CreatedItem):
        return {"uuid": obj.uuid, "kind": obj.kind, "layers": list(obj.layers), "name": obj.name}
    if isinstance(obj, OverlaySegment | OverlayPolygon | OverlayCircle | RuleAreaSpec):
        d = {k: _jsonable(getattr(obj, k)) for k in obj.__slots__}  # type: ignore[attr-defined]
        return {"type": type(obj).__name__, **d}
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(obj, list | tuple | set | frozenset):
        items = sorted(obj) if isinstance(obj, set | frozenset) else obj  # pyright: ignore[reportUnknownArgumentType]
        return [_jsonable(v) for v in items]  # pyright: ignore[reportUnknownVariableType]
    return obj


_SPEC_TYPES: Final = {c.__name__: c for c in (OverlaySegment, OverlayPolygon, OverlayCircle, RuleAreaSpec)}


def spec_from_json(d: dict[str, Any]) -> CreateSpec:
    cls = _SPEC_TYPES[d["type"]]
    kw: dict[str, Any] = {}
    for k, v in d.items():
        if k == "type":
            continue
        if isinstance(v, list):
            v = tuple(tuple(p) if isinstance(p, list) else p for p in v)  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
        kw[k] = v
    return cls(**kw)


class SessionLog:
    """Append-only JSONL file. Every line is one event with ``seq``, ``t`` (UTC ISO time) and ``event``.

    The file is opened in append mode for each event and flushed + fsynced; nothing is ever rewritten.
    The first line of a new file is an ``open`` event carrying ``schema``.
    """

    def __init__(
        self, path: str | os.PathLike[str], *, clock: Callable[[], _dt.datetime] | None = None
    ) -> None:
        self.path = Path(path)
        self._clock = clock or (lambda: _dt.datetime.now(_dt.UTC))
        self._seq = 0
        if self.path.exists():
            for ev in self.read(self.path):
                self._seq = max(self._seq, int(ev.get("seq", 0)))
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.append("open", schema=SESSION_SCHEMA)

    def append(self, event: str, **data: Any) -> dict[str, Any]:
        self._seq += 1
        record = {"seq": self._seq, "t": self._clock().isoformat(timespec="milliseconds"), "event": event}
        record.update({k: _jsonable(v) for k, v in data.items()})
        line = json.dumps(record, separators=(",", ":"), ensure_ascii=False, sort_keys=False) + "\n"
        with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        return record

    @staticmethod
    def read(path: str | os.PathLike[str]) -> Iterator[dict[str, Any]]:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)

    @staticmethod
    def created_items(path: str | os.PathLike[str]) -> list[CreatedItem]:
        """Items created in the logged session and not deleted since (for ``adopt_created``)."""
        alive: dict[str, CreatedItem] = {}
        for ev in SessionLog.read(path):
            for c in ev.get("created", []):
                alive[c["uuid"]] = CreatedItem(c["uuid"], c["kind"], tuple(c["layers"]), c.get("name", ""))
            for gone in (*ev.get("deleted", []), *ev.get("missing", [])):
                alive.pop(gone, None)
        return list(alive.values())


# --------------------------------------------------------------------------- session + transactions


class TransactionError(Exception):
    pass


class RevertDetected(TransactionError):
    """The live board equals an earlier checkpoint: the user undid copperlint's work."""

    def __init__(self, checkpoint: Checkpoint) -> None:
        super().__init__(f"live board matches earlier checkpoint {checkpoint.id} ({checkpoint.label})")
        self.checkpoint = checkpoint


class TxState(Enum):
    OPEN = "open"
    PENDING = "pending"
    """The commit waits for a person's decision: no more steps; accept commits it (with the HARD gate),
    reject rolls it back."""
    COMMITTED = "committed"
    ROLLED_BACK = "rolled_back"
    REVERTED = "reverted"
    EMPTY = "empty"
    """Closed without any applied step (nothing to gate)."""


@dataclass(frozen=True, slots=True)
class SyncReport:
    revert_to: Checkpoint | None = None
    user_moved: tuple[str, ...] = ()
    bulk: bool = False  # the change was too large to hold automatically; see Session.pending_bulk


@dataclass(frozen=True, slots=True)
class BulkChange:
    """Parts changed at once in KiCad (an Update PCB from Schematic, a select-all move) that were not held
    automatically; the person decides whether to hold them."""

    uuids: tuple[str, ...]
    at: float


@dataclass(frozen=True, slots=True)
class RollbackOutcome:
    restored: tuple[str, ...]
    conflicts: tuple[str, ...]
    removed: tuple[str, ...]
    recreated: tuple[CreatedItem, ...]
    exact: bool


@dataclass(frozen=True, slots=True)
class CommitOutcome:
    committed: bool
    hard_before: int
    hard_after: int
    rollback: RollbackOutcome | None = None
    pending: bool = False
    """The commit waits for a person; ``hard_after`` is then the count now, not yet gated."""


@dataclass(frozen=True, slots=True)
class RevertOutcome:
    commit: CommitOutcome
    txn: int
    restored: tuple[str, ...]
    conflicts: tuple[str, ...]


class Session:
    """One live session on one board. At most one transaction is open at a time.

    A user change touching more than ``max(BULK_MIN_PARTS, BULK_FRACTION of the footprints)`` parts at once is
    a bulk change: its parts stay held, as one pending decision, until a person says ``hold`` or ``leave``.
    Both numbers are heuristics (a person rarely drags more than a few parts by hand; a bulk update touches
    most of the board), not derived from KiCad."""

    BULK_MIN_PARTS = 20
    BULK_FRACTION = 0.10

    def __init__(
        self,
        bridge: BridgePort,
        log: SessionLog,
        hard_count: HardCounter,
        *,
        extra_held: Callable[[], Collection[str]] | None = None,
        intent_hash: Callable[[], str] | None = None,
    ) -> None:
        self.bridge = bridge
        self.log = log
        self.hard_count = hard_count
        self.intent_hash = intent_hash
        self._extra_held = extra_held
        self.session_held: set[str] = set()
        self.pending_bulk: BulkChange | None = None
        self.checkpoints: list[Checkpoint] = []
        self._known: LiveState | None = None
        self._open: Transaction | None = None
        self._specs: dict[str, CreateSpec] = {}

    # ------------------------------------------------------------------ live state

    def live(self) -> LiveState:
        return LiveState.of(self.bridge.placements())

    @property
    def known(self) -> LiveState | None:
        """The live state copperlint last saw (after its own steps or a sync)."""
        return self._known

    def reset_known(self, live: LiveState | None = None) -> LiveState:
        """Take the live board as the known state without creating holds (after a re-attach: KiCad may
        have reloaded an older file, which is not a user edit)."""
        state = live if live is not None else self.live()
        self._known = state
        self.log.append("known_reset", hash=state.hash)
        return state

    def mark_reverted(self, checkpoint: Checkpoint) -> Transaction | None:
        """After a sync found a revert: the open transaction (if any) ends as reverted."""
        tx = self.open_transaction
        if tx is not None:
            tx.state = TxState.REVERTED
            self.log.append("txn_reverted", txn=tx.id, checkpoint=checkpoint.id)
        return tx

    def bulk_limit(self, footprints: int) -> int:
        """A change touching more parts than this is a bulk change."""
        return max(self.BULK_MIN_PARTS, int(footprints * self.BULK_FRACTION))

    def decide_bulk(self, hold: bool) -> tuple[str, ...]:
        """Settle the pending bulk change: hold its parts, or leave them movable. Returns the parts held."""
        pending = self.pending_bulk
        if pending is None:
            return ()
        self.pending_bulk = None
        if hold:
            fresh = tuple(u for u in pending.uuids if u not in self.session_held)
            self.session_held.update(pending.uuids)
            self.log.append("hold", ids=list(pending.uuids), source="bulk_change")
            return fresh
        self.log.append("bulk_change_decided", decision="leave", count=len(pending.uuids))
        return ()

    def restore_pending_bulk(self, uuids: Collection[str]) -> None:
        """A pending bulk change from an earlier run of this board, still undecided."""
        if uuids:
            self.pending_bulk = BulkChange(tuple(sorted(uuids)), time.time())
            self.log.append("bulk_pending", ids=list(self.pending_bulk.uuids), restored=True)

    def release_all(self) -> list[str]:
        """Drop every session hold and any pending bulk change. Never unlocks anything in KiCad."""
        released = sorted(self.session_held | set(self.pending_bulk.uuids if self.pending_bulk else ()))
        self.session_held.clear()
        self.pending_bulk = None
        self.log.append("hold_released", ids=released, all=True)
        return released

    def held(self) -> frozenset[str]:
        extra = frozenset(self._extra_held()) if self._extra_held is not None else frozenset()
        pending = frozenset(self.pending_bulk.uuids) if self.pending_bulk is not None else frozenset()
        return frozenset(self.session_held) | extra | pending

    def _checkpoint(self, label: str, state: LiveState, hard: int | None) -> Checkpoint:
        intent = None if self.intent_hash is None else self.intent_hash()
        cp = Checkpoint(len(self.checkpoints), label, state, hard, intent)
        self.checkpoints.append(cp)
        self._known = state
        return cp

    def sync(self) -> SyncReport:
        """Compare the live board with the last state copperlint knew of."""
        live = self.live()
        known = self._known
        if known is None:
            self._known = live
            return SyncReport()
        if live.hash == known.hash:
            return SyncReport()
        for cp in reversed(self.checkpoints):
            if cp.state.hash == live.hash:
                self._known = live
                self.log.append("revert_detected", checkpoint=cp.id, label=cp.label, hash=live.hash)
                return SyncReport(revert_to=cp)
        before = known.by_uuid()
        moved = tuple(sorted(p.uuid for p in live.poses if p.uuid in before and before[p.uuid] != p))
        self._known = live
        if len(moved) > self.bulk_limit(len(live.poses)):
            old = self.pending_bulk.uuids if self.pending_bulk is not None else ()
            self.pending_bulk = BulkChange(tuple(sorted(set(old) | set(moved))), time.time())
            self.log.append("user_changes", moved=list(moved), newly_held=[], bulk=True, hash=live.hash)
            self.log.append("bulk_pending", ids=list(self.pending_bulk.uuids))
            return SyncReport(user_moved=moved, bulk=True)
        new_held = [u for u in moved if u not in self.session_held]
        self.session_held.update(moved)
        self.log.append("user_changes", moved=list(moved), newly_held=new_held, hash=live.hash)
        return SyncReport(user_moved=moved)

    # ------------------------------------------------------------------ transactions

    def begin(self, label: str = "") -> Transaction:
        if self.open_transaction is not None:
            raise TransactionError("a transaction is already open")
        self.sync()
        state = self._known if self._known is not None else self.live()
        hard = self.hard_count(state)
        cp = self._checkpoint(f"begin {label}".strip(), state, hard)
        tx = Transaction(self, cp, label)
        self._open = tx
        self.log.append("begin", txn=cp.id, label=label, hash=state.hash, hard=hard)
        return tx

    @property
    def open_transaction(self) -> Transaction | None:
        """The transaction not yet closed: open, or waiting for a person (``PENDING``)."""
        tx = self._open
        return tx if tx is not None and tx.state in (TxState.OPEN, TxState.PENDING) else None

    def clear_overlays(self) -> StepResult:
        """Remove every overlay / rule area the bridge knows copperlint created, as one commit.

        Runs as a step of the open transaction, else in its own transaction (begin, step, commit with the
        HARD gate), so every board change has a checkpoint."""
        ids = tuple(i.uuid for i in self.bridge.created_items())
        step = Step(delete=ids, message="copperlint: clear overlays")
        tx = self.open_transaction
        if tx is not None:
            result = tx.step(step)
        else:
            tx = self.begin("clear overlays")
            try:
                result = tx.step(step)
            except BaseException:
                if tx.steps == 0 and tx.state is TxState.OPEN:
                    tx.abandon("step_failed")
                raise
            tx.commit()
        self.log.append("clear_overlays", deleted=list(result.deleted), missing=list(result.missing))
        return result

    def checkpoint(self, checkpoint_id: int) -> Checkpoint:
        if not 0 <= checkpoint_id < len(self.checkpoints):
            raise TransactionError(f"no checkpoint {checkpoint_id}")
        return self.checkpoints[checkpoint_id]

    def revert_to(
        self,
        checkpoint_id: int,
        label: str = "",
        *,
        finish: Callable[[Transaction], CommitOutcome] | None = None,
    ) -> RevertOutcome:
        """Move footprints back to their poses at a checkpoint, as one gated transaction.

        Footprints the user changed or locked since (held or locked now), and side differences, are
        conflicts and stay where they are; nothing is ever unlocked. Overlays are not touched."""
        cp = self.checkpoint(checkpoint_id)
        tx = self.begin(label or f"revert to {cp.id}")
        now = self.live().by_uuid()
        held = self.held()
        transforms: list[FootprintTransform] = []
        conflicts: list[str] = []
        for uuid, t in sorted(cp.state.by_uuid().items()):
            cur = now.get(uuid)
            if cur is None:
                conflicts.append(uuid)
            elif (cur.x, cur.y, cur.rot, cur.side) == (t.x, t.y, t.rot, t.side):
                continue
            elif cur.locked or uuid in held or cur.side != t.side:
                conflicts.append(uuid)
            else:
                transforms.append(FootprintTransform(uuid, x=t.x, y=t.y, rot=t.rot))
        restored: tuple[str, ...] = ()
        try:
            if transforms:
                step = Step(transforms=tuple(transforms), message=f"copperlint: revert to checkpoint {cp.id}")
                restored = tx.step(step).moved
        except BaseException:
            if tx.steps == 0 and tx.state is TxState.OPEN:
                tx.abandon("step_failed")
            raise
        outcome = tx.commit() if finish is None else finish(tx)
        self.log.append(
            "revert_to", checkpoint=cp.id, txn=tx.id, restored=list(restored), conflicts=conflicts
        )
        return RevertOutcome(outcome, tx.id, restored, tuple(conflicts))


@dataclass
class Transaction:
    session: Session
    checkpoint: Checkpoint
    label: str = ""
    state: TxState = TxState.OPEN
    steps: int = 0
    _after: dict[str, FootprintPose] = field(default_factory=lambda: {})
    _created: dict[str, CreatedItem] = field(default_factory=lambda: {})
    _deleted: dict[str, CreatedItem] = field(default_factory=lambda: {})

    @property
    def id(self) -> int:
        return self.checkpoint.id

    @property
    def moved_uuids(self) -> tuple[str, ...]:
        """Footprints the steps of this transaction changed."""
        return tuple(sorted(self._after))

    def _require_open(self, *, pending_too: bool = False) -> None:
        if self.state is not TxState.OPEN and not (pending_too and self.state is TxState.PENDING):
            raise TransactionError(f"transaction {self.id} is {self.state.value}")

    def _sync_or_revert(self) -> None:
        report = self.session.sync()
        if report.revert_to is not None:
            self.state = TxState.REVERTED
            self.session.log.append("txn_reverted", txn=self.id, checkpoint=report.revert_to.id)
            raise RevertDetected(report.revert_to)

    def abandon(self, reason: str = "") -> None:
        """Close a transaction that applied nothing (e.g. its first step was refused or KiCad stayed
        busy). Touches nothing in KiCad; refused once a step was applied (commit or roll back instead)."""
        self._require_open()
        if self.steps or self._created or self._deleted or self._after:
            raise TransactionError(f"transaction {self.id} applied steps; commit or roll it back")
        self.state = TxState.EMPTY
        self.session.log.append("txn_empty", txn=self.id, reason=reason)

    def hold_for_approval(self, note: str | None = None) -> CommitOutcome:
        """Turn a commit into one that waits for a person. Nothing changes in KiCad (the steps already are
        KiCad commits) and no HARD gate runs until ``commit(accept=True)``."""
        self._require_open()
        self._sync_or_revert()
        s = self.session
        live = s.live()
        hard_before = self.checkpoint.hard if self.checkpoint.hard is not None else 0
        hard_now = s.hard_count(live)
        self.state = TxState.PENDING
        s.log.append("txn_pending", txn=self.id, steps=self.steps, hard_before=hard_before,
                     hard_now=hard_now, hash=live.hash, **_noted(note))  # fmt: skip
        return CommitOutcome(False, hard_before, hard_now, pending=True)

    def step(self, step: Step, *, release: Collection[str] = (), note: str | None = None) -> StepResult:
        """Apply one step (one KiCad commit). ``release``: held footprints this step may still change
        (a human locking a part the session holds); KiCad locks are never released."""
        self._require_open()
        self._sync_or_revert()
        s = self.session
        known_before = {i.uuid: i for i in s.bridge.created_items()}
        result = s.bridge.apply_step(step, held=s.held() - frozenset(release))
        if not result.committed:
            s.log.append("step_noop", txn=self.id, message=step.message, unchanged=list(result.unchanged),
                         missing=list(result.missing))  # fmt: skip
            return result
        self.steps += 1
        ordered_specs = [c for c in step.create if not isinstance(c, RuleAreaSpec)]
        ordered_specs += [c for c in step.create if isinstance(c, RuleAreaSpec)]
        for item, spec in zip(result.created, ordered_specs, strict=True):
            s._specs[item.uuid] = spec  # pyright: ignore[reportPrivateUsage]
            self._created[item.uuid] = item
        for uuid in result.deleted:
            if uuid in self._created:
                del self._created[uuid]
            elif uuid in known_before:
                self._deleted[uuid] = known_before[uuid]
        live = s.live()
        now = live.by_uuid()
        for uuid in result.moved:
            self._after[uuid] = now[uuid]
        s._checkpoint(f"txn {self.id} step {self.steps}", live, None)  # pyright: ignore[reportPrivateUsage]
        s.log.append(
            "step",
            txn=self.id,
            message=step.message,
            moved=list(result.moved),
            before=list(result.before),
            after=[now[u] for u in result.moved],
            unchanged=list(result.unchanged),
            created=list(result.created),
            specs={i.uuid: s._specs[i.uuid] for i in result.created},  # pyright: ignore[reportPrivateUsage]
            deleted=list(result.deleted),
            missing=list(result.missing),
            hash=live.hash,
            **_noted(note),
        )
        return result

    def commit(
        self, *, allow_hard_rise: str | None = None, accept: bool = False, note: str | None = None
    ) -> CommitOutcome:
        """Close the transaction. The HARD gate rolls it back when the count rose, with one narrow exception:
        ``allow_hard_rise`` (a non-empty reason, passed only by the person's "Clear the board" action) keeps
        the change although the count rose, and logs who allowed it and the counts.

        ``accept``: also close a transaction that waits for a person (their yes); the gate is the same."""
        self._require_open(pending_too=accept)
        self._sync_or_revert()
        s = self.session
        live = s.live()
        hard_before = self.checkpoint.hard if self.checkpoint.hard is not None else 0
        hard_after = s.hard_count(live)
        if s.intent_hash is not None and s.intent_hash() != self.checkpoint.intent:
            # the intent changed during the transaction: count the start placement under it too
            was, hard_before = hard_before, s.hard_count(self.checkpoint.state)
            s.log.append("gate_rebased", txn=self.id, hard_before_was=was, hard_before=hard_before)
        if hard_after > hard_before:
            if allow_hard_rise:
                s.log.append("hard_rise_allowed", txn=self.id, reason=allow_hard_rise,
                             hard_before=hard_before, hard_after=hard_after)  # fmt: skip
            else:
                s.log.append("hard_rose", txn=self.id, hard_before=hard_before, hard_after=hard_after)
                rb = self.rollback(reason="hard_rose")
                return CommitOutcome(False, hard_before, hard_after, rb)
        self.state = TxState.COMMITTED
        s._checkpoint(f"commit {self.id}", live, hard_after)  # pyright: ignore[reportPrivateUsage]
        s.log.append("commit", txn=self.id, steps=self.steps, hard_before=hard_before, hard_after=hard_after,
                     hash=live.hash, **_noted(note))  # fmt: skip
        return CommitOutcome(True, hard_before, hard_after)

    def rollback(self, reason: str = "requested") -> RollbackOutcome:
        """Undo this transaction's effects with one compensating commit (never forcing anything)."""
        self._require_open(pending_too=True)
        s = self.session
        live = s.live()
        now = live.by_uuid()
        origin = self.checkpoint.state.by_uuid()
        held = s.held()
        transforms: list[FootprintTransform] = []
        conflicts: list[str] = []
        for uuid, after in sorted(self._after.items()):
            cur = now.get(uuid)
            target = origin.get(uuid)
            if cur is None or target is None:
                conflicts.append(uuid)
            elif cur == target:
                continue
            elif cur != after or cur.locked or uuid in held:
                conflicts.append(uuid)  # the user changed or locked it since; leave it alone
            else:
                transforms.append(
                    FootprintTransform(uuid, x=target.x, y=target.y, rot=target.rot, side=Side(target.side))
                )
        alive = {i.uuid for i in s.bridge.created_items()}
        remove = tuple(u for u in self._created if u in alive)
        recreate_ids = [u for u in self._deleted if u in s._specs]  # pyright: ignore[reportPrivateUsage]
        specs = [s._specs[u] for u in recreate_ids]  # pyright: ignore[reportPrivateUsage]
        overlay_specs = [c for c in specs if not isinstance(c, RuleAreaSpec)]
        if overlay_specs and s.bridge.overlay_layer is None:
            specs = [c for c in specs if isinstance(c, RuleAreaSpec)]
        step = Step(
            transforms=tuple(transforms),
            create=tuple(specs),
            delete=remove,
            message=f"copperlint: roll back {self.label or self.id}",
        )
        result = s.bridge.apply_step(step, held=held - {t.uuid for t in transforms})
        for item, spec in zip(result.created, [c for c in specs if not isinstance(c, RuleAreaSpec)]
                              + [c for c in specs if isinstance(c, RuleAreaSpec)], strict=True):  # fmt: skip
            s._specs[item.uuid] = spec  # pyright: ignore[reportPrivateUsage]
        after_live = s.live()
        self.state = TxState.ROLLED_BACK
        s._checkpoint(f"rollback {self.id}", after_live, self.checkpoint.hard)  # pyright: ignore[reportPrivateUsage]
        outcome = RollbackOutcome(
            restored=result.moved,
            conflicts=tuple(conflicts),
            removed=result.deleted,
            recreated=result.created,
            exact=after_live.hash == self.checkpoint.state.hash,
        )
        s.log.append(
            "rollback",
            txn=self.id,
            reason=reason,
            restored=list(outcome.restored),
            conflicts=list(outcome.conflicts),
            deleted=list(result.deleted),
            missing=list(result.missing),
            created=list(result.created),
            exact=outcome.exact,
            hash=after_live.hash,
        )
        return outcome
