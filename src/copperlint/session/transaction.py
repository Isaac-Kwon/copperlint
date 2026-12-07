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


# --------------------------------------------------------------------------- session log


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
    COMMITTED = "committed"
    ROLLED_BACK = "rolled_back"
    REVERTED = "reverted"


@dataclass(frozen=True, slots=True)
class SyncReport:
    revert_to: Checkpoint | None = None
    user_moved: tuple[str, ...] = ()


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


class Session:
    """One live session on one board. At most one transaction is open at a time."""

    def __init__(
        self,
        bridge: BridgePort,
        log: SessionLog,
        hard_count: HardCounter,
        *,
        extra_held: Callable[[], Collection[str]] | None = None,
    ) -> None:
        self.bridge = bridge
        self.log = log
        self.hard_count = hard_count
        self._extra_held = extra_held
        self.session_held: set[str] = set()
        self.checkpoints: list[Checkpoint] = []
        self._known: LiveState | None = None
        self._open: Transaction | None = None
        self._specs: dict[str, CreateSpec] = {}

    # ------------------------------------------------------------------ live state

    def live(self) -> LiveState:
        return LiveState.of(self.bridge.placements())

    def held(self) -> frozenset[str]:
        extra = frozenset(self._extra_held()) if self._extra_held is not None else frozenset()
        return frozenset(self.session_held) | extra

    def _checkpoint(self, label: str, state: LiveState, hard: int | None) -> Checkpoint:
        cp = Checkpoint(len(self.checkpoints), label, state, hard)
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
        new_held = [u for u in moved if u not in self.session_held]
        self.session_held.update(moved)
        self._known = live
        self.log.append("user_changes", moved=list(moved), newly_held=new_held, hash=live.hash)
        return SyncReport(user_moved=moved)

    # ------------------------------------------------------------------ transactions

    def begin(self, label: str = "") -> Transaction:
        if self._open is not None and self._open.state is TxState.OPEN:
            raise TransactionError("a transaction is already open")
        self.sync()
        state = self._known if self._known is not None else self.live()
        hard = self.hard_count(state)
        cp = self._checkpoint(f"begin {label}".strip(), state, hard)
        tx = Transaction(self, cp, label)
        self._open = tx
        self.log.append("begin", txn=cp.id, label=label, hash=state.hash, hard=hard)
        return tx

    def clear_overlays(self) -> StepResult:
        """Remove every overlay / rule area the bridge knows copperlint created (one commit)."""
        ids = tuple(i.uuid for i in self.bridge.created_items())
        result = self.bridge.apply_step(Step(delete=ids, message="copperlint: clear overlays"))
        self.log.append("clear_overlays", deleted=list(result.deleted), missing=list(result.missing))
        return result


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

    def _require_open(self) -> None:
        if self.state is not TxState.OPEN:
            raise TransactionError(f"transaction {self.id} is {self.state.value}")

    def _sync_or_revert(self) -> None:
        report = self.session.sync()
        if report.revert_to is not None:
            self.state = TxState.REVERTED
            self.session.log.append("txn_reverted", txn=self.id, checkpoint=report.revert_to.id)
            raise RevertDetected(report.revert_to)

    def step(self, step: Step) -> StepResult:
        self._require_open()
        self._sync_or_revert()
        s = self.session
        known_before = {i.uuid: i for i in s.bridge.created_items()}
        result = s.bridge.apply_step(step, held=s.held())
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
        )
        return result

    def commit(self) -> CommitOutcome:
        self._require_open()
        self._sync_or_revert()
        s = self.session
        live = s.live()
        hard_before = self.checkpoint.hard if self.checkpoint.hard is not None else 0
        hard_after = s.hard_count(live)
        if hard_after > hard_before:
            s.log.append("hard_rose", txn=self.id, hard_before=hard_before, hard_after=hard_after)
            rb = self.rollback(reason="hard_rose")
            return CommitOutcome(False, hard_before, hard_after, rb)
        self.state = TxState.COMMITTED
        s._checkpoint(f"commit {self.id}", live, hard_after)  # pyright: ignore[reportPrivateUsage]
        s.log.append("commit", txn=self.id, steps=self.steps, hard_before=hard_before, hard_after=hard_after,
                     hash=live.hash)  # fmt: skip
        return CommitOutcome(True, hard_before, hard_after)

    def rollback(self, reason: str = "requested") -> RollbackOutcome:
        """Undo this transaction's effects with one compensating commit (never forcing anything)."""
        self._require_open()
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
