"""Placement variants in the daemon: a set of candidate placements of one scope, read and picked by a person.

``VariantService`` belongs to one ``AssemblyService`` (one per board session). A run takes the board and the
plan as they are, replays the assembly steps of the scope on an in-memory copy once per strategy and seed
(``MemBackend``: nothing reaches KiCad, the plan file or the board file), ranks the results from row
quantities (``solver.variants.rank``) and writes ``copperlint/variants@0`` documents beside the intent
(``<intent dir>/variants/<set>/``, next to ``assembly.yaml``), so a set and its pick record outlive a daemon
restart; a new set of a scope replaces the scope's older sets. The coarse routing preview is made for every
variant, the full one for the top K (``variants_route``); the routed scratch copies stay in the session's
scratch folder, never beside the board or the intent.

Who may do what: an agent may run and read; only a person picks (``variants_pick``, ``human:`` actors, the
window's login). A pick is checked in this order: the set is not stale, the variant exists and is ready,
every moved part is still free (locked, held and hand-group parts refuse the whole pick), the HARD gate on
a preview, then one transaction with one KiCad undo step. A commit the gate rolls back leaves the board as
it was. There is no "apply anyway".
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import logging
import multiprocessing
import os
import pickle
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import numpy as np

from copperlint import _native
from copperlint.assembling import (
    Assembler,
    AssemblyError,
    Commit,
    Pose,
    Snapshot,
    StrategyHooks,
    _copper_note,  # pyright: ignore[reportPrivateUsage]
    _copper_refs,  # pyright: ignore[reportPrivateUsage]
    _copper_stop,  # pyright: ignore[reportPrivateUsage]
    _run_copper,  # pyright: ignore[reportPrivateUsage]
    lift_redone,
)
from copperlint.core.model import Placement, fab_hash, intent_hash
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.daemon.errors import CODES, ServiceError
from copperlint.daemon.session_locks import answer_lock
from copperlint.intent.assembly import edits
from copperlint.intent.variants import model as vm
from copperlint.pipeline import PipelineError
from copperlint.rules.engine import lint
from copperlint.rules.report import score_key
from copperlint.solver.actions import frozen_rows
from copperlint.solver.assemble.stage import StageMemo
from copperlint.solver.variants import ids as vids
from copperlint.solver.variants import plan as vplan
from copperlint.solver.variants import rank as vrank
from copperlint.variants_route import (
    CoarsePreview,
    FullRoute,
    PreviewError,
    coarse_preview,
    full_preview,
    route_doc,
)

if TYPE_CHECKING:
    from copperlint.daemon.assembly import AssemblyService
    from copperlint.daemon.board import BoardSession
    from copperlint.daemon.jobs import Job

JsonDict = dict[str, Any]
MAX_AUTO_STEPS: Final = 400
"""Most assembly steps one run of a variant takes (a count, never time)."""
LOG: Final = logging.getLogger(__name__)
MAX_WORKERS: Final = 4
CANCEL_POLL_S: Final = 0.5
"""How often a set waiting on its worker processes looks at the job's cancel flag."""
ROWS_PER_PAGE: Final = 8
PAGE_CHARS: Final = 5500
"""A read page stays under the MCP page budget (6000 characters) with room for the envelope."""
LABELS: Final = "ABCDEFGH"
REFERENCE_LABEL: Final = "now"
"""Label of the reference row: the board as it is."""
MESSAGE_MAX: Final = 80
"""Longest KiCad commit message of a pick."""
LOCK_WAIT_S: Final = 5.0
_ANSWER_ACTOR: Final = "variants"
# fixed notes: a note carries no path, no random name and no exception text, so a route document is repeatable
_COPY_NOTE: Final = "the board could not be copied from the session"
_COPY_NOTES: Final = {
    "kicad_busy": "KiCad was busy, so the board could not be copied",
    "not_connected": "KiCad is not connected, so the board could not be copied",
}
SET_ID: Final = re.compile(r"vs-[0-9a-f]{10}")
VARIANT_ID: Final = re.compile(r"va-[0-9a-f]{10}")
LOCKED_CODES: Final = ("locked", "held", "hand_group")
NESTED_NOTE: Final = (
    "a group inside another group is placed again where it stands and no strategy changes that, "
    "so the set has one candidate"
)
SET_FILES: Final = re.compile(r"(?:index|va-[0-9a-f]{10}(?:\.route)?)\.json(?:\.tmp)?")
"""The files a set folder holds (all written here); pruning an old set removes only these."""


# ---------------------------------------------------------------------------------------------- memory board


class MemBackend:
    """The assembler's backend over memory: the board snapshot and the plan document are copies, a commit
    only moves the poses of the copy. Used by one run on one thread. The state hash after a commit is a
    digest of the poses that differ from the start board, so two runs that reach the same board share it
    (and a memo hit)."""

    def __init__(self, snap: Snapshot, doc: dict[str, Any]) -> None:
        self.actor = _ANSWER_ACTOR
        self.snap = snap
        self._origin = snap
        self.doc = copy.deepcopy(doc)

    def snapshot(self) -> Snapshot:
        return self.snap

    def read_plan(self) -> dict[str, Any] | None:
        return copy.deepcopy(self.doc)

    def write_plan(self, doc: dict[str, Any]) -> None:
        self.doc = copy.deepcopy(doc)

    def plan_path(self) -> str:
        return ""

    def commit(
        self, poses: Mapping[int, Pose], label: str, release: Sequence[int], expected_state: str
    ) -> Commit:
        pl = self.snap.placement
        x, y, rot = pl.x.copy(), pl.y.copy(), pl.rot.copy()
        for r, (px, py, pr) in sorted(poses.items()):
            x[r], y[r], rot[r] = int(px), int(py), int(pr)
        parked = self.snap.parked - frozenset(release)
        o = self._origin.placement
        rows = np.flatnonzero((x != o.x) | (y != o.y) | (rot != o.rot))
        digest = hashlib.sha256(
            vids.canonical(
                [
                    self._origin.state_hash,
                    [[int(r), int(x[r]), int(y[r]), int(rot[r])] for r in rows],
                    sorted(parked),
                ]
            ).encode()
        ).hexdigest()
        self.snap = dataclasses.replace(
            self.snap,
            placement=dataclasses.replace(pl, x=x, y=y, rot=rot),
            parked=parked,
            state_hash="mem:" + digest[:24],
        )
        return Commit(True, self.snap.hard, self.snap.hard, len(poses))

    def now(self) -> str | None:
        return None


# ---------------------------------------------------------------------------------------------- strategies


def _h(seed: int, text: str) -> int:
    return int.from_bytes(hashlib.sha256(f"{seed}:{text}".encode()).digest()[:4], "big")


def hooks_for(kind: str, seed: int, roots: Sequence[str] = ()) -> StrategyHooks | None:
    """The assembler hooks of a strategy: only the order or set of what a run tries, never a pose.
    ``roots``: the clusters the run places again (the ``seed`` strategy drops the best clean site of one of
    them, picked by the seed). ``None`` for a strategy with no hook (``seed`` with no roots changes only the
    plan's seed; ``vplan.NOT_BUILT`` strategies are refused before any run)."""
    if kind == "floor_order":

        def order(plan: Any, snap: Snapshot, cur: dict[str, tuple[int, int]]) -> dict[str, tuple[int, int]]:
            out = dict(cur)
            for c in plan.clusters:
                if c.parent is None and cur.get(c.id, (2, 0))[0] >= 2:
                    out[c.id] = (2, _h(seed, c.id) % 1_000_000)
            return out

        return StrategyHooks(floor_order=order)
    if kind == "rotations":
        # two opposite quarter turns per cluster, which pair picked by the seed and the cluster
        def quarters(c: Any) -> tuple[int, ...]:
            k = _h(seed, str(getattr(c, "id", ""))) % 2
            return (k, k + 2)

        return StrategyHooks(rotations=quarters)
    if kind == "nearest_site":
        return StrategyHooks(nearest_site=lambda mode: True)
    if kind == "seed" and roots:
        pick = sorted(roots)[_h(seed, "floor_skip") % len(roots)]
        return StrategyHooks(floor_skip=lambda c: 1 if getattr(c, "id", None) == pick else 0)
    return None


# ---------------------------------------------------------------------------------------------- one run


class Refusal(Exception):
    """A variants run that cannot start: one clear reason instead of a set of failed rows."""

    def __init__(self, code: str, message: str, details: JsonDict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def service_error(self) -> ServiceError:
        return ServiceError(self.code, self.message, details=self.details)


@dataclass(frozen=True, slots=True)
class Start:
    """What every run of a set starts from (made once, before any run; plain data, so it pickles)."""

    base: Snapshot
    """The board as it is: a variant's moves are its differences from it."""
    snap: Snapshot
    """The board the runs start on (board scope: the bodies placed again are lifted beside the outline)."""
    doc: dict[str, Any]
    """The plan with the scope's clusters ready to be placed again."""
    scope: str
    roots: tuple[str, ...]
    """The clusters placed again."""
    kept: tuple[tuple[str, str], ...] = ()
    """Clusters of the scope left where they are, with the reason (``copper``: their tracks hold a part)."""
    sub: frozenset[str] | None = None
    """Cluster scope: the clusters of the subtree."""
    inside: frozenset[int] | None = None
    """Cluster scope: the rows of the subtree's members."""
    nested: bool = False
    """Cluster scope: the cluster has a parent, so it is placed again where it stands (one run)."""


@dataclass(frozen=True, slots=True)
class RunResult:
    run: vplan.Run
    vid: str
    status: str  # ready | failed | capped
    moves: dict[str, tuple[int, int, int]] = field(default_factory=lambda: {})
    error: str | None = None
    deterministic: bool = True
    final: Placement | None = None
    bodies: dict[str, Any] = field(default_factory=lambda: {})
    statuses: dict[str, str] = field(default_factory=lambda: {})
    on_copper: dict[str, Any] = field(default_factory=lambda: {})
    """``progress.on_copper`` entries of moved parts the run changed (``None``: the entry goes): a pick writes
    them, so a part a step of the run put onto its own net's copper is not held by that copper afterwards."""
    error_code: str = "failed"

    def moves_hash(self) -> str | None:
        """The run's ``moves_hash``; ``None`` for a failed run."""
        return None if self.status == "failed" else vids.moves_hash(_moves_doc(self.moves))


def scope_doc(scope: str) -> JsonDict:
    return {"board": True} if scope == vplan.BOARD else {"cluster": scope}


def replace_ops(doc: Mapping[str, Any], scope: str) -> list[JsonDict]:
    """The window-only ``replace_cluster`` ops that make the scope's clusters ready to be placed again."""
    by = {c["id"]: c for c in doc.get("clusters", [])}
    if scope != vplan.BOARD:
        if scope not in by:
            raise ValueError(f"no cluster {scope!r} in the plan")
        return [{"op": "replace_cluster", "cluster": scope}]
    return [
        {"op": "replace_cluster", "cluster": c["id"]}
        for c in doc.get("clusters", [])
        if c.get("parent") is None and c.get("status", "todo") == "placed"
    ]


RERUN_KEYS: Final = ("compact", "compact_note", "fill", "refine")
"""Board-wide steps a board variant runs again after its floors (their ``progress`` marks are dropped)."""


def prepare_scope(base: Snapshot, doc: Mapping[str, Any] | None, scope: str) -> Start:
    """Check that a set of the scope can be made and make what its runs start from. Raises ``Refusal``:
    ``no_plan`` (no assembly plan), ``copper_held`` (tracks hold every part a run could move, or every
    placed group of the scope), ``nothing_placed`` (nothing in the scope was placed by Assemble), or the
    plan's own refusal of placing the cluster again. A board scope places every free top cluster again
    together; a top cluster whose parts include one its tracks hold is left out (``kept``). Copper a committed
    step put a part onto (the plan's ``progress.on_copper``) holds nothing here, as in an Assemble run."""
    if doc is None:
        raise Refusal("no_plan", "there is no assembly plan: propose and approve an assembly plan first")
    run_copper = _run_copper(doc)
    if run_copper:
        base = dataclasses.replace(base, run_copper=run_copper)
    if _copper_stop(base):
        raise Refusal("copper_held", _copper_note(base), {"parts": _copper_refs(base)[:20]})
    held = base.copper_held
    work: dict[str, Any] = copy.deepcopy(dict(doc))
    by = {c["id"]: c for c in work.get("clusters", [])}
    if scope != vplan.BOARD:
        if scope not in by:
            raise Refusal("unknown_cluster", f"no cluster {scope!r} in the plan")
        if by[scope].get("status", "todo") != "placed":
            raise Refusal("nothing_placed", f"{scope} is not placed yet: run Assemble first")
        sub = subtree_ids(work, scope)
        inside = scope_rows(work, sub, base.static)
        if inside & held:
            raise Refusal(
                "copper_held",
                f"tracks hold parts of {scope}; remove those tracks in KiCad to let them move",
                {"parts": _copper_refs(base, inside)[:20]},
            )
        new, res = edits.apply_ops(work, [replace_ops(work, scope)[0]], base.static, base.intent, "person")
        bad = next((r["error"] for r in res if not r["ok"]), None)
        if bad is not None:
            raise Refusal(str(bad.get("code") or "invalid_plan"), str(bad.get("message") or "refused"))
        work = new
        for c in work["clusters"]:
            if c["id"] not in sub and c.get("status", "todo") != "placed":
                c["status"] = "skipped"
        # a cluster's set moves only that cluster's subtree: the rest of the plan is left out of the run and
        # its rows are frozen, so no step can place or move them
        outside = frozenset(set(range(len(base.static.footprints))) - inside)
        snap = dataclasses.replace(base, frozen=base.frozen | outside)
        nested = by[scope].get("parent") is not None
        return Start(base, snap, work, scope, (scope,), (), frozenset(sub), frozenset(inside), nested)
    placed = [op["cluster"] for op in replace_ops(work, scope)]
    if not placed:
        raise Refusal(
            "nothing_placed", "no group on the board was placed by Assemble yet: run Assemble first"
        )
    roots: list[str] = []
    kept: list[tuple[str, str]] = []
    for cid in placed:
        if scope_rows(work, subtree_ids(work, cid), base.static) & held:
            kept.append((cid, "copper"))
            continue
        op = {"op": "replace_cluster", "cluster": cid}
        new, res = edits.apply_ops(work, [op], base.static, base.intent, "person")
        bad = next((r["error"] for r in res if not r["ok"]), None)
        if bad is not None:
            kept.append((cid, str(bad.get("code") or "refused")))
            continue
        work = new
        roots.append(cid)
    if not roots:
        if any(why == "copper" for _c, why in kept):
            raise Refusal(
                "copper_held",
                "tracks hold a part of every placed group; remove those tracks in KiCad to let them move",
                {"kept": [{"cluster": c, "reason": r} for c, r in kept]},
            )
        raise Refusal(
            "nothing_placed",
            "no placed group can be placed again (a person places them)",
            {"kept": [{"cluster": c, "reason": r} for c, r in kept]},
        )
    prog = work.setdefault("progress", {})
    prog["redo_scope"] = "board"
    for k in RERUN_KEYS:
        prog.pop(k, None)
    snap, _lifted = lift_redone(base, work, roots)
    return Start(base, snap, work, scope, tuple(roots), tuple(kept))


def run_one(
    start: Start,
    run: vplan.Run,
    base_ref: Mapping[str, Any],
    memo: StageMemo | None,
    cancelled: Callable[[], bool],
) -> RunResult:
    """One strategy run on a memory copy. A run that cannot finish (a step that needs a person, a stop) is a
    ``failed`` row with the reason, never an exception. Only the ``seed`` strategy changes the plan's seed:
    the others steer with their hooks alone, so they share stage and floor results through ``memo``."""
    scope = start.scope
    vid = vids.variant_id(
        base_ref, scope_doc(scope), {"kind": run.kind, "params": dict(run.params)}, run.seed
    )

    def fail(msg: str, code: str) -> RunResult:
        return RunResult(run, vid, "failed", error=msg[:300], error_code=code)

    if run.kind in vplan.NOT_BUILT:  # refused with the request; a direct call says the same
        return fail(f"the {run.kind} strategy is not built yet", "not_built")
    work: dict[str, Any] = copy.deepcopy(start.doc)
    if run.kind == "seed":
        work.setdefault("progress", {})["seed"] = run.seed
    mem = MemBackend(start.snap, work)
    asm = Assembler(mem, stage_memo=memo, hooks=hooks_for(run.kind, run.seed, start.roots))
    sub = None if start.sub is None else set(start.sub)
    ran: dict[str, Any] = {"stopped": "max_steps", "time_capped": []}
    try:
        if sub is None:
            ran = asm.auto(MAX_AUTO_STEPS, cancelled=cancelled)
        else:
            for _ in range(MAX_AUTO_STEPS):
                if _scope_done(mem.doc, sub):
                    ran["stopped"] = "done"
                    break
                step = asm.auto(1, cancelled=cancelled)
                ran["time_capped"] += step.get("time_capped", [])
                if step["stopped"] not in ("max_steps", "done"):
                    ran["stopped"] = step["stopped"]
                    break
                if step["stopped"] == "done":
                    ran["stopped"] = "done"
                    break
    except AssemblyError as exc:
        return fail(exc.message, exc.code)
    if ran["stopped"] != "done":
        return fail(f"the run stopped: {ran['stopped']}", "stopped")
    capped = bool(ran.get("time_capped"))
    base = start.base
    moves = diff_moves(base, mem.snap.placement)
    if start.inside is not None:
        keys = {base.static.footprints[r].key for r in start.inside}
        moves = {k: v for k, v in moves.items() if k in keys}
    bodies, statuses = plan_delta(start.doc, mem.doc)
    if sub is not None:
        # a cluster inside a root is staged in place and the assembler rebases the root's body to the
        # committed poses: that body is kept too (any changed body holding a moved part), or the next load
        # would take the pick's own moves for a person's and hold those parts
        moved = set(moves)
        bodies = {k: v for k, v in bodies.items() if k in sub or moved & set(v.get("rel") or {})}
        statuses = {k: v for k, v in statuses.items() if k in sub}
    return RunResult(
        run,
        vid,
        "capped" if capped else "ready",
        moves,
        None,
        not capped,
        mem.snap.placement,
        bodies,
        statuses,
        on_copper_delta(start.doc, mem.doc, moves),
    )


# ---------------------------------------------------------------------------------------------- many runs

_WORKER: dict[str, Any] = {}
"""A worker process's start, base and memo (set once by ``_worker_init``)."""


def _watch_parent() -> None:
    """End this worker when the daemon is gone, however it ended (a detached one leaves by ``os._exit``)."""
    parent = multiprocessing.parent_process()
    if parent is None:
        return

    def watch() -> None:
        parent.join()  # returns when the parent's sentinel fires
        os._exit(1)

    threading.Thread(target=watch, name="copperlint-parent-watch", daemon=True).start()


def _worker_init(payload: Any, cancel: Any) -> None:
    _watch_parent()
    try:
        start, base_ref = pickle.loads(payload)
    except Exception:  # noqa: BLE001 - the parent sees BrokenProcessPool and reruns the set in its thread
        os._exit(3)
    _WORKER.update(start=start, base_ref=base_ref, cancel=cancel, memo=StageMemo())


def _worker_run(run: vplan.Run) -> RunResult:
    w = _WORKER
    return run_one(w["start"], run, w["base_ref"], w["memo"], w["cancel"].is_set)


def _pickled(*objs: Any) -> bytes | None:
    try:
        return pickle.dumps(objs)
    except (pickle.PicklingError, TypeError, AttributeError):
        return None


_POOLS: list[ProcessPoolExecutor] = []
"""Pools with live worker processes (``terminate_workers`` ends them before a hard exit)."""


def _kill(pool: ProcessPoolExecutor) -> None:
    """Stop a pool's processes now (their runs are discarded) and forget it."""
    # private, but the only handle on the processes; None once shutdown() ran (a second kill)
    procs = list((getattr(pool, "_processes", None) or {}).values())
    pool.shutdown(wait=False, cancel_futures=True)
    for p in procs:
        try:
            p.terminate()
        except (OSError, ValueError, AttributeError):
            pass
    if pool in _POOLS:
        _POOLS.remove(pool)


def terminate_workers() -> None:
    """End every worker process still running; call it before ``os._exit``."""
    for pool in list(_POOLS):
        _kill(pool)


def worker_count(runs: int) -> int:
    """Processes for a set: at most ``MAX_WORKERS``, half the cores, one per run."""
    return max(1, min(MAX_WORKERS, (os.cpu_count() or 2) // 2, runs))


def compute_runs(
    start: Start,
    runs: Sequence[vplan.Run],
    base_ref: JsonDict,
    n: int,
    workers: int,
    cancelled: Callable[[], bool],
    notes: list[str] | None = None,
) -> tuple[list[RunResult], int]:
    """The runs of a set, in run order, ``workers`` at a time (processes; 1: in this thread), until the
    ``n``-th distinct ``moves_hash`` appears (``plan.cut_index``). Returns the results up to that run and
    the number of runs computed. Runs of the last batch past the cut are discarded, so the set is the same
    for any number of workers (I-7). Each process keeps its own memo; a memo hit is the recompute.
    When the processes cannot be used the runs go to this thread and the reason is appended to ``notes``."""
    out: list[RunResult] = []
    computed = 0

    def cut() -> int | None:
        return vplan.cut_index([r.moves_hash() for r in out], n)

    def in_thread() -> tuple[list[RunResult], int]:
        memo = StageMemo()
        done: list[RunResult] = []
        count = 0
        for run in runs:
            if cancelled():
                break
            done.append(run_one(start, run, base_ref, memo, cancelled))
            count += 1
            end = vplan.cut_index([r.moves_hash() for r in done], n)
            if end is not None:
                return done[:end], count
        return done, count

    payload = _pickled(start, base_ref) if workers > 1 else None
    if workers > 1 and payload is None:
        _fallback(notes, "the board input cannot be sent to a worker process")
        workers = 1
    if workers <= 1:
        return in_thread()
    mp = multiprocessing.get_context("spawn")
    stop = mp.Event()
    pool = ProcessPoolExecutor(
        max_workers=workers, mp_context=mp, initializer=_worker_init, initargs=(payload, stop)
    )
    _POOLS.append(pool)
    try:
        for i in range(0, len(runs), workers):
            if cancelled():
                stop.set()
                break
            futs = [pool.submit(_worker_run, r) for r in runs[i : i + workers]]
            pending = set(futs)
            while pending:
                _done, pending = wait(pending, timeout=CANCEL_POLL_S)
                if cancelled():
                    stop.set()  # the workers' runs stop at their next step
            out += [f.result() for f in futs]
            computed += len(futs)
            end = cut()
            if end is not None:
                return out[:end], computed
        return out, computed
    except BrokenProcessPool:
        _fallback(notes, "a worker process could not start or read the board")
        _kill(pool)
        return in_thread()
    except BaseException:
        _kill(pool)
        raise
    finally:
        if pool in _POOLS:  # an earlier _kill already ended and forgot it
            if cancelled():
                _kill(pool)
            else:
                pool.shutdown(wait=True)
                _POOLS.remove(pool)


def _fallback(notes: list[str] | None, why: str) -> None:
    LOG.warning("variants: running the set in one thread (slower): %s", why)
    if notes is not None:
        notes.append(why)


def subtree_ids(doc: Mapping[str, Any], cid: str) -> set[str]:
    out = {cid}
    while True:
        more = {c["id"] for c in doc["clusters"] if c.get("parent") in out} - out
        if not more:
            return out
        out |= more


def scope_rows(doc: Mapping[str, Any], sub: set[str], static: Any) -> set[int]:
    """Rows of the members of the clusters in ``sub``."""
    rows: set[int] = set()
    for c in doc["clusters"]:
        if c["id"] in sub:
            for m in c.get("members", []):
                r = static.index.get(m["id"] if isinstance(m, Mapping) else m)
                if r is not None:
                    rows.add(r)
    return rows


def _scope_done(doc: Mapping[str, Any], sub: set[str]) -> bool:
    return all(c.get("status", "todo") in ("placed", "skipped") for c in doc["clusters"] if c["id"] in sub)


def diff_moves(base: Snapshot, after: Placement) -> dict[str, tuple[int, int, int]]:
    out: dict[str, tuple[int, int, int]] = {}
    pl = base.placement
    for i, fp in enumerate(base.static.footprints):
        if bool(pl.locked[i]):
            continue
        a = (int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]))
        b = (int(after.x[i]), int(after.y[i]), int(after.rot[i]))
        if a != b:
            out[fp.key] = b
    return out


def plan_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> tuple[JsonDict, dict[str, str]]:
    """The cluster bodies and statuses a run changed in the plan (what a pick writes to the plan file)."""
    ob = (before.get("progress") or {}).get("bodies") or {}
    nb = (after.get("progress") or {}).get("bodies") or {}
    bodies = {k: copy.deepcopy(v) for k, v in sorted(nb.items()) if ob.get(k) != v}
    old = {c["id"]: c.get("status") for c in before.get("clusters", [])}
    statuses = {
        c["id"]: str(c.get("status"))
        for c in after.get("clusters", [])
        if old.get(c["id"]) != c.get("status")
    }
    return bodies, dict(sorted(statuses.items()))


def on_copper_delta(
    before: Mapping[str, Any], after: Mapping[str, Any], moved: Mapping[str, Any]
) -> dict[str, Any]:
    """The ``progress.on_copper`` entries of the ``moved`` parts that differ after a run (``None``: the run
    took the entry away, the part no longer stands on copper a step put it onto)."""
    ob = (before.get("progress") or {}).get("on_copper") or {}
    nb = (after.get("progress") or {}).get("on_copper") or {}
    return {k: copy.deepcopy(nb.get(k)) for k in sorted(moved) if nb.get(k) != ob.get(k)}


# ---------------------------------------------------------------------------------------------- numbers


def hpwl_mm(base: Snapshot, pl: Placement) -> float:
    from copperlint.core.geometry import pad_center_on_board

    boxes: dict[str, list[int]] = {}
    for i, fp in enumerate(base.static.footprints):
        for pad in fp.pads:
            if not pad.net:
                continue
            c = pad_center_on_board(pad, int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]), int(pl.side[i]))
            b = boxes.setdefault(pad.net, [c[0], c[1], c[0], c[1]])
            b[0], b[1], b[2], b[3] = min(b[0], c[0]), min(b[1], c[1]), max(b[2], c[0]), max(b[3], c[1])
    return round(sum(nm_to_mm(b[2] - b[0]) + nm_to_mm(b[3] - b[1]) for b in boxes.values()), 3)


def spread_ratio(base: Snapshot, moves: Mapping[str, tuple[int, int, int]], pl: Placement) -> float:
    """Bounding-box area of the moved parts over that of all parts on the outline's box (a column only)."""
    if not moves:
        return 0.0
    idx = base.static.index
    xs = [int(pl.x[idx[k]]) for k in moves]
    ys = [int(pl.y[idx[k]]) for k in moves]
    ax, ay = [int(v) for v in pl.x], [int(v) for v in pl.y]
    mine = max(1, (max(xs) - min(xs)) * (max(ys) - min(ys)))
    allb = max(1, (max(ax) - min(ax)) * (max(ay) - min(ay)))
    return round(min(1.0, mine / allb), 4)


def score_doc(summary: Mapping[str, Any]) -> JsonDict:
    hard, mag, soft = score_key(summary)
    by: JsonDict = {}
    for rule, row in sorted(summary.get("by_rule", {}).items()):
        by[rule] = [int(row.get("count", 0)), float(row.get("magnitude", 0.0)), float(row.get("cost", 0.0))]
    top = dict(sorted(by.items(), key=lambda kv: (-kv[1][0], kv[0]))[:12])
    return {"hard": hard, "hard_mag": mag, "soft": soft, "by_rule": dict(sorted(top.items()))}


def reference_row(snap: Snapshot) -> JsonDict:
    """The board as it is, scored as a variant row is: the reference a set is read against (no moves)."""
    rep = lint(
        snap.static, snap.placement, snap.routing, snap.intent, snap.fab, snap.ruleset, facts=snap.facts
    )
    cp = coarse_preview(snap.static, snap.placement, snap.routing, snap.intent, snap.fab, snap.facts, {})
    rudy = cp.rudy
    return {
        "label": REFERENCE_LABEL,
        "moves_hash": vids.moves_hash([]),
        "score": score_doc(rep["body"]["summary"]),
        "metrics": {
            "moved": 0, "spread_ratio": 0.0, "hpwl_mm": hpwl_mm(snap, snap.placement),
            "rudy_peak": float(rudy["peak_utilisation"]),
            "rudy_overflow_tiles": sum(1 for u in rudy["util_permille"] if u > 1000),
            "coarse": {"open": cp.open, "connections": cp.connections}, "route": None,
        },
    }  # fmt: skip


def _moves_doc(moves: Mapping[str, tuple[int, int, int]]) -> list[JsonDict]:
    return [vm.move_doc(k, *p) for k, p in sorted(moves.items())]


def _write(path: Path, doc: Mapping[str, Any]) -> None:
    text = vm.dumps(doc)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _read(path: Path) -> JsonDict | None:
    try:
        return vm.loads(path.read_text(encoding="utf-8"))
    except (OSError, vm.VariantsError):
        return None


# ---------------------------------------------------------------------------------------------- the service


class VariantService:
    def __init__(self, asm: AssemblyService, session: BoardSession) -> None:
        self.asm = asm
        self.s = session
        self._latest: dict[str, str] = {}
        """Scope -> the newest set id (the set a read without ``set`` shows); filled from the sets beside the
        intent when this session has made none of the scope yet."""
        self._guard = threading.Lock()

    # -- storage

    def _root(self) -> Path:
        """``variants/`` beside the intent (the folder of ``assembly.yaml``), where the sets are kept."""
        plan = self.s.assembly_plan_path()
        if plan is None:
            raise ServiceError("unavailable", "the session has no project folder for variants")
        return Path(plan).parent / "variants"

    def _scratch(self) -> Path:
        """The session's scratch folder: a full route's routed copies go there, never beside the intent."""
        tmp = self.s._tmp_dir  # pyright: ignore[reportPrivateUsage]
        if tmp is None:
            raise ServiceError("unavailable", "the session has no scratch folder for variants")
        return Path(tmp)

    def _folder(self, set_id: str) -> Path:
        """The set's folder; the id is checked and the path must stay inside the session's variants folder."""
        if not SET_ID.fullmatch(set_id):
            raise ServiceError("invalid_arguments", "not a variants set id")
        root = self._root().resolve()
        folder = (root / set_id).resolve()
        if folder.parent != root:
            raise ServiceError("invalid_arguments", "not a variants set id")
        return folder

    def _index(self, scope: str, set_id: str | None = None) -> JsonDict | None:
        if set_id:
            return _read(self._folder(set_id) / "index.json")
        with self._guard:
            sid = self._latest.get(scope)
        idx = None if sid is None else _read(self._folder(sid) / "index.json")
        if idx is None:  # none made here yet, or another session of the board replaced it: the newest kept
            sid = self._kept_set(scope)
            idx = None if sid is None else _read(self._folder(sid) / "index.json")
            with self._guard:
                if idx is None:
                    self._latest.pop(scope, None)
                else:
                    self._latest[scope] = str(sid)
        return idx

    def _sets_of(self, scope: str) -> list[tuple[int, str]]:
        """``(mtime_ns, set id)`` of the readable sets of ``scope`` beside the intent."""
        try:
            root = self._root()
            folders = [f for f in root.iterdir() if f.is_dir() and SET_ID.fullmatch(f.name)]
        except (OSError, ServiceError):
            return []
        want = scope_doc(scope)
        out: list[tuple[int, str]] = []
        for f in folders:
            idx = _read(f / "index.json")
            if idx is not None and idx.get("scope") == want and idx.get("set") == f.name:
                try:
                    out.append(((f / "index.json").stat().st_mtime_ns, f.name))
                except OSError:
                    continue
        return sorted(out)

    def _kept_set(self, scope: str) -> str | None:
        """The newest set of ``scope`` kept beside the intent (after a daemon restart), or ``None``."""
        sets = self._sets_of(scope)
        return sets[-1][1] if sets else None

    def _prune(self, scope: str, keep: str) -> None:
        """A new set of a scope replaces the older ones: their files go (only the files a set holds; a folder
        with anything else in it stays)."""
        for _mt, sid in self._sets_of(scope):
            if sid == keep:
                continue
            folder = self._folder(sid)
            try:
                for f in folder.iterdir():
                    if f.is_file() and SET_FILES.fullmatch(f.name):
                        f.unlink()
                if not any(folder.iterdir()):
                    folder.rmdir()
            except OSError as exc:
                LOG.warning("variants: an older set could not be removed: %s", type(exc).__name__)

    def _variant(self, set_id: str, vid: str) -> JsonDict | None:
        if not VARIANT_ID.fullmatch(vid):
            raise ServiceError("unknown_variant", f"no variant {vid!r}", http_status=404)
        return _read(self._folder(set_id) / f"{vid}.json")

    # -- the base a set stands on

    def _current(self, snap: Any = None) -> JsonDict:
        snap = snap if snap is not None else self.s.assembly_snapshot()
        doc = self.asm.plan_doc()
        return {
            "state_hash": snap.state_hash,
            "plan_hash": None if doc is None else str(doc.get("plan_hash") or "") or None,
            "intent_hash": intent_hash(snap.intent),
            "fab_hash": fab_hash(snap.fab),
            "kernel_version": str(_native.KERNEL_VERSION),
        }

    # -- run

    def run(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """Start a variants run as an assembly job; nothing is applied. Agents may run."""
        scope = str(args.get("scope") or vplan.BOARD)
        raw = args.get("strategies") or ()
        try:
            req = vplan.Request(
                n=int(args.get("n", 4)),
                strategies=tuple(str(x) for x in raw),
                route_top_k=int(args.get("route_top_k", 2)),
                seed=int(args.get("seed", 0)),
            )
            vplan.check_request(req)
        except (ValueError, TypeError) as exc:
            raise ServiceError("invalid_arguments", str(exc)) from exc
        if self.s.assembly_plan_path() is None:
            raise ServiceError("unavailable", "the session has no project folder for variants")
        self._root()
        self._scratch()
        try:  # one clear refusal now, before a job starts (no plan, copper, nothing placed)
            prepare_scope(self.s.assembly_snapshot(), self.asm.plan_doc(), scope)
        except Refusal as exc:
            raise exc.service_error() from exc

        def body(job: Any) -> tuple[str, JsonDict]:
            return self._run_body(job, scope, req)

        job = self.asm._launch(actor, 0.0, body, variants="run", scope=scope)  # pyright: ignore[reportPrivateUsage]
        return {"kind": "variants_run", "scope": scope, "job": job.id, "applied": False}

    def _run_body(self, job: Job, scope: str, req: vplan.Request) -> tuple[str, JsonDict]:
        snap = self.s.assembly_snapshot()
        doc = self.asm.plan_doc()
        base = self._current(snap)
        cancelled: Callable[[], bool] = job.cancel.is_set
        try:
            start = prepare_scope(snap, doc, scope)
        except Refusal as exc:
            raise exc.service_error() from exc
        runs = vplan.plan_runs(scope, True, req, nested=start.nested)
        workers = worker_count(len(runs))
        notes: list[str] = []
        results, _computed = compute_runs(start, runs, base, req.n, workers, cancelled, notes)
        if cancelled():
            return "cancelled", {"set": None}
        request = {
            "n": req.n,
            "strategies": list(req.strategies),
            "route_top_k": req.route_top_k,
            "seed": req.seed,
            "mode": req.mode,
        }
        sid = vids.set_id(base, scope_doc(scope), request)
        note = NESTED_NOTE if start.nested else None
        out = self.build_set(
            snap, base, scope, sid, request, req, results, cancelled, left=start.kept, note=note
        )
        with self._guard:
            self._latest[scope] = sid
        self._prune(scope, sid)
        emit = getattr(self.s, "_emit", None)
        if emit is not None:
            emit("variants", set=sid, scope=scope)
        return "done", {
            "set": sid,
            "scope": scope,
            "variants": len(out["variants"]),
            "dropped": len(out["dropped"]),
            "workers": 1 if notes else workers,
            "fallback": notes[0] if notes else None,
            **({"note": note} if note else {}),
        }

    def build_set(
        self,
        snap: Snapshot,
        base: JsonDict,
        scope: str,
        sid: str,
        request: JsonDict,
        req: vplan.Request,
        results: Sequence[RunResult],
        cancelled: Callable[[], bool],
        *,
        left: Sequence[tuple[str, str]] = (),
        note: str | None = None,
    ) -> JsonDict:
        """Score, dedup, rank and write a set. Pure of the board except for the files it writes. The index
        carries the board as it is as a ``reference`` row (no moves, never picked, not one of the N), the
        clusters the runs left where they are (``kept``) and ``note``, why the set has fewer runs."""
        folder = self._folder(sid)
        ready = [r for r in results if r.status != "failed"]
        failed = [r for r in results if r.status == "failed"]
        kept, dropped = vplan.dedup([(r.vid, vids.moves_hash(_moves_doc(r.moves)), r) for r in ready], req.n)
        info: dict[str, JsonDict] = {}
        coarse: dict[str, CoarsePreview] = {}
        for _vid, mh, r in kept:
            assert r.final is not None
            rep = lint(
                snap.static, r.final, snap.routing, snap.intent, snap.fab, snap.ruleset, facts=snap.facts
            )
            cp = coarse_preview(
                snap.static, snap.placement, snap.routing, snap.intent, snap.fab, snap.facts, r.moves
            )
            coarse[r.vid] = cp
            rudy = cp.rudy
            info[r.vid] = {
                "moves_hash": mh,
                "score": score_doc(rep["body"]["summary"]),
                "metrics": {
                    "moved": len(r.moves),
                    "spread_ratio": spread_ratio(snap, r.moves, r.final),
                    "hpwl_mm": hpwl_mm(snap, r.final),
                    "rudy_peak": float(rudy["peak_utilisation"]),
                    "rudy_overflow_tiles": sum(1 for u in rudy["util_permille"] if u > 1000),
                    "coarse": {"open": cp.open, "connections": cp.connections},
                    "route": None,
                },
            }

        def cand(r: RunResult) -> vrank.Candidate:
            i = info.get(r.vid)
            if i is None:
                return vrank.Candidate(r.vid, r.run.kind, r.run.seed, "failed", 0, 0.0, 0.0, 0)
            m = i["metrics"]["route"]
            return vrank.Candidate(
                r.vid, r.run.kind, r.run.seed, r.status, i["score"]["hard"], i["score"]["hard_mag"],
                i["score"]["soft"], i["metrics"]["coarse"]["open"],
                None if m is None else m["route_open"],
                None if m is None else m["routed_key"][0],
                None if m is None else m["routed_key"][1],
                None if m is None else m["routed_key"][2],
            )  # fmt: skip

        by_vid = {r.vid: r for _v, _m, r in kept}
        by_vid.update({r.vid: r for r in failed})
        fulls: dict[str, FullRoute] = {}
        order = vrank.rank([cand(r) for r in by_vid.values()], req.route_top_k)
        board_file = self._board_file()
        notes: dict[str, str] = {}
        source, why = (None, "")
        todo = [it.candidate.id for it in order[: req.route_top_k] if it.candidate.status == "ready"]
        if todo and board_file is None:
            why = "the session has no board file to name a scratch copy after"
        elif todo:
            source, why, _code = self._source_text()
        for vid in todo:
            if cancelled():
                notes[vid] = "the run was cancelled before this variant was routed"
                continue
            if board_file is None or source is None:
                notes[vid] = why
                continue
            try:
                full = full_preview(
                    board_file, by_vid[vid].moves, self._scratch(), vid,
                    fab=self._fab_spec(snap), intent=snap.intent, seed=by_vid[vid].run.seed,
                    source_text=source,
                )  # fmt: skip
            except (PreviewError, PipelineError, OSError, ValueError, AssemblyError) as exc:
                notes[vid] = _route_note(exc)
                continue
            fulls[vid] = full
            info[vid]["metrics"]["route"] = full.metrics
        order = vrank.rank([cand(r) for r in by_vid.values()], req.route_top_k)
        rows: list[JsonDict] = []
        for item in order:
            c, r = item.candidate, by_vid[item.candidate.id]
            label = LABELS[item.rank - 1] if item.rank <= len(LABELS) else str(item.rank)
            i = info.get(c.id) or _failed_info(r)
            rows.append(
                {
                    "id": c.id, "rank": item.rank, "label": label, "strategy": c.strategy, "seed": c.seed,
                    "status": c.status, "moves_hash": i["moves_hash"], "score": i["score"],
                    "metrics": i["metrics"], "rank_basis": item.basis,
                }
            )  # fmt: skip
            vdoc: JsonDict = {
                "schema": vm.SCHEMA, "kind": "variant", "set": sid, "id": c.id, "base": base,
                "strategy": {"kind": c.strategy, "params": dict(r.run.params)}, "seed": c.seed,
                "status": c.status, "deterministic": r.deterministic,
                "moves": _moves_doc(r.moves) if c.status != "failed" else [],
                "score": i["score"], "metrics": i["metrics"],
                "bodies": r.bodies, "statuses": r.statuses,
            }  # fmt: skip
            if r.on_copper and c.status != "failed":
                vdoc["on_copper"] = r.on_copper
            if r.error:
                vdoc["error"] = {"code": r.error_code, "message": r.error}
            _write(folder / f"{c.id}.json", vdoc)
            if c.id in coarse:
                f = fulls.get(c.id)
                _write(
                    folder / f"{c.id}.route.json",
                    route_doc(sid, c.id, base, coarse[c.id], None if f is None else f.doc, notes.get(c.id)),
                )
        index: JsonDict = {
            "schema": vm.SCHEMA, "kind": "index", "set": sid, "scope": scope_doc(scope), "base": base,
            "request": request, "variants": rows, "picked": None,
            "dropped": [{"id": a, "same_as": b} for a, b in dropped],
            "reference": reference_row(snap),
        }  # fmt: skip
        if left:
            index["kept"] = [{"cluster": c, "reason": r} for c, r in left]
        if note:
            index["note"] = note
        _write(folder / "index.json", index)
        return index

    def _fab_spec(self, snap: Any) -> str | None:
        spec = getattr(self.s, "_fab_spec", None)
        return spec if isinstance(spec, str) else fab_spec(snap)

    def _source_text(self) -> tuple[str | None, str, str]:
        """The board as the session holds it now (live copper and poses included, whether or not the file on
        disk was saved), read through the session. ``(None, note, code)`` when it cannot be read: the note is
        a fixed sentence, the code the error's own (``kicad_busy``, ``not_connected`` or ``unavailable``)."""
        fn = getattr(self.s, "scratch_copy_text", None)
        if fn is None:
            return None, "this session cannot copy its board", "unavailable"
        try:
            return str(fn()), "", ""
        except ServiceError as exc:
            return None, _COPY_NOTES.get(exc.code, _COPY_NOTE), exc.code
        except (OSError, ValueError):
            return None, _COPY_NOTE, "unavailable"

    def _board_file(self) -> Path | None:
        p = getattr(self.s, "_board_path", None)
        return None if p is None else Path(p)

    # -- reads

    def read(self, scope: str | None, variant: str | None, cursor: str | None, *, compact: bool) -> JsonDict:
        """The rank table, or with ``variant`` (an id or label, ``<id>.<offset>`` for a later page) one
        variant's moves, paged. Keys are the assembly result's own (``body`` holds the set's head)."""
        scope = scope or vplan.BOARD
        out: JsonDict = {"kind": "variants", "status": "none", "body": {"scope": scope, "set": None}}
        job = self.asm._job  # pyright: ignore[reportPrivateUsage]
        running = job is not None and bool(job.meta.get("variants")) and job.status in ("queued", "running")
        if running and job is not None:
            out.update(status="running", job=job.id)
        failed = _failed_job(job, scope)
        if failed is not None:  # the last variants job of this scope ended without a result: say why
            out["body"]["failed_job"] = failed
        idx = self._index(scope)
        if idx is None:
            return out
        cur = self._current()
        stale = vm.stale_reason(idx["base"], cur)
        body: JsonDict = {"scope": scope, "set": idx["set"], "base": idx["base"], "stale": stale is not None}
        if stale:
            body["reason"] = stale
        if idx["picked"] is not None:
            body["picked"] = idx["picked"]["id"]
        if idx["dropped"]:
            body["dropped"] = len(idx["dropped"])
        ref = idx.get("reference")
        if ref is not None:  # the board as it is, for comparison: not a variant, never picked
            sc = ref["score"]
            body["reference"] = {
                "label": ref["label"], "hard": sc["hard"], "hard_mag": sc["hard_mag"], "soft": sc["soft"],
                "coarse_open": ref["metrics"]["coarse"]["open"],
            }  # fmt: skip
        if idx.get("kept"):
            body["kept"] = idx["kept"]
        if idx.get("note"):
            body["note"] = idx["note"]
        if failed is not None:
            body["failed_job"] = failed
        out["body"] = body
        if not running:
            out["status"] = "ready"
        if variant is not None:
            return self._show(idx, variant, out, cur)
        rows = [_table_row(r, self._error_of(idx["set"], r)) for r in idx["variants"]]
        out["rows"] = rows[:ROWS_PER_PAGE]
        out["page"] = {"total": len(rows), "returned": len(out["rows"]), "next_cursor": None}
        return out

    def _error_of(self, set_id: str, row: Mapping[str, Any]) -> str | None:
        """Why a failed row did not finish (its variant file's ``error``); ``None`` for any other row."""
        if row["status"] != "failed":
            return None
        v = self._variant(set_id, str(row["id"]))
        err = None if v is None else v.get("error")
        return str(err["message"]) if isinstance(err, Mapping) else None

    def _route_of(self, set_id: str, vid: str) -> JsonDict | None:
        if not VARIANT_ID.fullmatch(vid):
            return None
        return _read(self._folder(set_id) / f"{vid}.route.json")

    def _show(self, idx: JsonDict, variant: str, out: JsonDict, cur: Mapping[str, Any]) -> JsonDict:
        name, _, off = variant.partition(".")
        if off and not off.isdigit():
            raise ServiceError("cursor_invalid", "not a variants cursor")
        offset = int(off or 0)
        row = next((r for r in idx["variants"] if r["id"] == name or r["label"] == name), None)
        if row is None:
            raise ServiceError("unknown_variant", f"no variant {name!r} in this set", http_status=404)
        v = self._variant(idx["set"], row["id"])
        route = self._route_of(idx["set"], row["id"])
        body: JsonDict = {
            **out["body"],
            "variant": row["id"],
            "label": row["label"],
            "row": _table_row(row, self._error_of(idx["set"], row)),
        }
        if v is not None:
            body["strategy"] = v["strategy"]["kind"]
            body["deterministic"] = v["deterministic"]
            if "error" in v:
                body["error"] = v["error"]["message"]
                body["error_code"] = v["error"]["code"]
        if route is not None and offset == 0:
            body["route"] = _route_view(route, vm.route_stale(route["base"], cur))
        moves = (
            []
            if v is None
            else [{"t": "m", "id": m["id"], "pose": [m["x_mm"], m["y_mm"], m["rot_deg"]]} for m in v["moves"]]
        )
        n = ROWS_PER_PAGE * 8
        while True:
            chunk = moves[offset : offset + n]
            end = offset + len(chunk)
            page = {
                "total": len(moves), "returned": len(chunk),
                "next_cursor": f"{row['id']}.{end}" if end < len(moves) else None,
            }  # fmt: skip
            res = {**out, "body": body, "rows": chunk, "page": page}
            if len(json.dumps(res, separators=(",", ":"), ensure_ascii=False)) <= PAGE_CHARS or n <= 1:
                return res
            n = max(1, n // 2)

    def route_doc(self, scope: str, vid: str) -> JsonDict:
        """The routing preview document of a variant (``GET variants/<id>/route``)."""
        idx = self._index(scope)
        if idx is None or not any(r["id"] == vid for r in idx["variants"]):
            raise ServiceError("unknown_variant", f"no variant {vid!r}", http_status=404)
        doc = self._route_of(idx["set"], vid)
        if doc is None:
            raise ServiceError("not_found", "this variant has no routing preview", http_status=404)
        stale = vm.route_stale(doc["base"], self._current())
        return {**doc, "stale": stale}

    def board_svg(self, scope: str, vid: str, opts: Mapping[str, Any]) -> str:
        """The board with one variant's poses (``GET variants/<id>/board.svg``). ``tracks`` and ``congestion``
        draw the routing preview, ``diff`` marks the moved parts. ``ratsnest`` draws the open links: after a
        full route the links the routed copy left open, before one the airwires of every connection (nothing
        of the candidate is routed yet)."""
        from copperlint.render.svg import GhostRoute, HeatGrid, RenderOptions, VariantMarks, render_svg

        idx = self._index(scope)
        if idx is None or not any(r["id"] == vid for r in idx["variants"]):
            raise ServiceError("unknown_variant", f"no variant {vid!r}", http_status=404)
        v = self._variant(idx["set"], vid)
        if v is None:
            raise ServiceError("unknown_variant", f"no variant {vid!r}", http_status=404)
        snap = self.s.assembly_snapshot()
        poses = tuple(
            (str(m["id"]), *vm.move_pose(m)) for m in v["moves"] if str(m["id"]) in snap.static.index
        )
        route = self._route_of(idx["set"], vid)
        ghost = heat = marks = None
        if route is not None and opts.get("tracks") and route["full"] is not None:
            f = route["full"]
            ghost = GhostRoute(
                layers=tuple(f["layers"]),
                tracks=tuple(
                    (
                        int(t[0]),
                        mm_to_nm(t[1]),
                        mm_to_nm(t[2]),
                        mm_to_nm(t[3]),
                        mm_to_nm(t[4]),
                        mm_to_nm(t[5]),
                    )
                    for t in f["tracks"]
                ),
                vias=tuple((mm_to_nm(x), mm_to_nm(y), mm_to_nm(d)) for x, y, d in f["vias"]),
            )
        if route is not None and opts.get("congestion"):
            heat = HeatGrid.from_rudy(route["rudy"])
        full = None if route is None else route["full"]
        routed = full is not None
        opens: tuple[tuple[int, int, int, int], ...] = ()
        if opts.get("ratsnest") and full is not None:
            opens = tuple(
                (mm_to_nm(o[1]), mm_to_nm(o[2]), mm_to_nm(o[3]), mm_to_nm(o[4])) for o in full["open"]
            )
        moved = tuple(p[0] for p in poses) if opts.get("diff") else ()
        if opens or opts.get("diff"):
            marks = VariantMarks(opens=opens, moved=moved)
        return render_svg(
            snap.static,
            snap.placement,
            snap.routing,
            (),
            RenderOptions(
                poses=poses,
                ghost_tracks=ghost,
                heat=heat,
                marks=marks,
                ratsnest=bool(opts.get("ratsnest")) and not routed,
            ),
        )

    # -- full route of one variant

    def route(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        scope = str(args.get("scope") or vplan.BOARD)
        vid = str(args.get("id") or "")
        idx = self._index(scope)
        if idx is None:
            raise ServiceError("not_found", "there is no variants set for this scope", http_status=404)
        if vm.stale_reason(idx["base"], self._current()) is not None:
            raise ServiceError("stale_state", "the board or the plan changed since this set", retryable=True)
        if not any(r["id"] == vid for r in idx["variants"]):
            raise ServiceError("unknown_variant", f"no variant {vid!r}", http_status=404)
        v = self._variant(idx["set"], vid)
        if v is None:
            raise ServiceError("unknown_variant", f"no variant {vid!r}", http_status=404)
        if v["status"] != "ready":
            raise ServiceError("variant_failed", "this variant did not finish", http_status=409)
        board = self._board_file()
        if board is None:
            raise ServiceError("unavailable", "the session has no board file to route a copy of")
        moves = {m["id"]: vm.move_pose(m) for m in v["moves"]}
        snap = self.s.assembly_snapshot()
        if self.asm._running():  # pyright: ignore[reportPrivateUsage]
            raise self.asm._busy()  # pyright: ignore[reportPrivateUsage]
        source, why, code = self._source_text()
        if source is None:
            raise ServiceError(
                "board_copy_failed", why, retryable=CODES.get(code, (False, 0))[0], details={"cause": code}
            )

        def body(job: Any) -> tuple[str, JsonDict]:
            try:
                full = full_preview(
                    board, moves, self._scratch(), vid, fab=self._fab_spec(snap), intent=snap.intent,
                    seed=int(v["seed"]), source_text=source,
                )  # fmt: skip
            except (PreviewError, PipelineError, OSError, ValueError) as exc:
                raise ServiceError(
                    "route_failed", _route_note(exc), details={"reason": _reason(exc)}
                ) from exc
            cp = coarse_preview(
                snap.static, snap.placement, snap.routing, snap.intent, snap.fab, snap.facts, moves
            )
            _write(
                self._folder(idx["set"]) / f"{vid}.route.json",
                route_doc(idx["set"], vid, idx["base"], cp, full.doc),
            )
            self._record_route(idx["set"], vid, full.metrics)
            return "done", {"id": vid, "completion": full.metrics["completion"], "open": full.metrics["open"]}

        job = self.asm._launch(actor, 0.0, body, variants="route", scope=scope)  # pyright: ignore[reportPrivateUsage]
        return {"kind": "variants_route", "id": vid, "job": job.id, "applied": False}

    def _record_route(self, set_id: str, vid: str, metrics: Mapping[str, Any]) -> None:
        """A full route's numbers go into the variant's row of the set and its own file, so the table, its
        sort and a reader show them (the rank stays the one the set was made with). With the assembly lock
        held, as a pick writes the index."""
        folder = self._folder(set_id)
        idx = _read(folder / "index.json")
        if idx is not None:
            for row in idx["variants"]:
                if row["id"] == vid:
                    row["metrics"]["route"] = dict(metrics)
                    _write(folder / "index.json", idx)
                    break
        v = _read(folder / f"{vid}.json")
        if v is not None:
            v["metrics"]["route"] = dict(metrics)
            _write(folder / f"{vid}.json", v)

    # -- preview and pick (a person's)

    def _check(
        self, args: Mapping[str, Any], actor: str
    ) -> tuple[JsonDict, JsonDict, JsonDict, dict[int, Pose], str, Any]:
        """Steps 1 to 3 of a pick. Returns (index, row, variant doc, poses by row, current state hash)."""
        if not actor.startswith("human:"):
            raise ServiceError("person_only", "only a person picks a variant, in the window", http_status=403)
        scope = str(args.get("scope") or vplan.BOARD)
        vid = str(args.get("id") or "")
        expected = args.get("expected_state_hash")
        if not isinstance(expected, str) or not expected:
            raise ServiceError(
                "invalid_arguments", "expected_state_hash is required: the state the table was shown on"
            )
        idx = self._index(scope, args.get("set"))
        if idx is None:
            raise ServiceError("not_found", "there is no variants set for this scope", http_status=404)
        snap = self.s.assembly_snapshot()
        cur = self._current(snap)
        reason = vm.stale_reason(idx["base"], cur)
        if reason is not None or expected != cur["state_hash"] or idx["base"]["state_hash"] != expected:
            raise ServiceError(
                "stale_state",
                f"the {reason or 'board'} changed since these variants were made; run them again",
                retryable=True,
                details={"reason": reason or "state", "current_state_hash": cur["state_hash"]},
            )
        row = next((r for r in idx["variants"] if r["id"] == vid), None)  # known rows only, then files
        v = None if row is None else self._variant(idx["set"], vid)
        if row is None or v is None:
            raise ServiceError("unknown_variant", f"no variant {vid!r} in this set", http_status=404)
        if v["status"] != "ready":
            err = v.get("error") or {}
            raise ServiceError(
                "variant_failed", str(err.get("message") or "this variant did not finish"), http_status=409
            )
        poses = self._free_poses(snap, v["moves"])
        return idx, row, v, poses, cur["state_hash"], snap

    def _free_poses(self, snap: Snapshot, moves: Sequence[Mapping[str, Any]]) -> dict[int, Pose]:
        """Rows and poses of ``moves``; any part that is locked, held or in a hand group refuses the whole."""
        static, pl = snap.static, snap.placement
        fixed = frozen_rows(static, pl, snap.intent)
        hand = self.asm.hand_fixed_keys()
        bad: dict[str, list[str]] = {}
        poses: dict[int, Pose] = {}
        for m in moves:
            key = str(m["id"])
            row = static.index.get(key)
            if row is None:
                raise ServiceError("unknown_variant", f"{key} is not on the board any more", http_status=409)
            why = None
            if bool(pl.locked[row]) or row in fixed:
                why = "locked"
            elif row in snap.frozen:
                why = "held"
            elif key in hand:
                why = "hand_group"
            if why:
                bad.setdefault(why, []).append(static.footprints[row].ref)
            poses[row] = vm.move_pose(m)
        if bad:
            code = next(c for c in LOCKED_CODES if c in bad)
            raise ServiceError(
                code,
                f"{', '.join(bad[code][:8])} cannot move ({code}); the whole pick is refused",
                http_status=409,
                details={"parts": {k: v[:20] for k, v in bad.items()}},
            )
        return poses

    def preview(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """What a pick would do: the moves, the score change and the HARD it would add. Nothing is applied."""
        idx, row, _v, poses, state, _snap = self._check(args, actor)
        view = self.s.preview_poses(poses, state)
        return {
            "kind": "variant_preview", "applied": False, "set": idx["set"], "id": row["id"],
            "label": row["label"], "preview": view, "start_state_hash": state,
        }  # fmt: skip

    def pick(self, args: Mapping[str, Any], actor: str, login: str | None = None) -> JsonDict:
        """Apply one variant: one transaction, one undo, the HARD gate; only a person (the window)."""
        with answer_lock(self.s.sid):  # a double click picks once
            if not self.asm.lock.acquire(timeout=LOCK_WAIT_S):
                raise self.asm._busy()  # pyright: ignore[reportPrivateUsage]
            try:
                return self._pick_locked(args, actor, login)
            finally:
                self.asm.lock.release()

    def _pick_locked(self, args: Mapping[str, Any], actor: str, login: str | None) -> JsonDict:
        idx, row, v, poses, state, snap = self._check(args, actor)
        view = self.s.preview_poses(poses, state)
        if view["would_raise_hard"]:
            raise ServiceError(
                "would_raise_hard",
                "this variant would add HARD findings; nothing was applied",
                details={
                    "hard_before": view["score_before"]["hard"],
                    "hard_after": view["score_after_est"]["hard"],
                    "new_hard": view["new_hard"],
                },
            )
        release = sorted(r for r in poses if r in snap.parked)  # parked parts it places end their hold
        label = f"copperlint: variant {row['label']}"[:MESSAGE_MAX]
        commit = self.s.assembly_commit(poses, label, release, state, actor)
        base: JsonDict = {
            "kind": "variant_pick", "set": idx["set"], "id": row["id"], "label": row["label"],
            "moved": len(poses), "txn": commit.txn,
        }  # fmt: skip
        if commit.pending:
            return {**base, "applied": False, "pending": True, "txn_state": "pending"}
        if not commit.committed:
            return {
                **base, "applied": False, "txn_state": "rolled_back",
                "hard_before": commit.hard_before, "hard_after": commit.hard_after,
            }  # fmt: skip
        recorded = self._record_plan(idx, v)
        picked: JsonDict = {
            "id": row["id"], "by": "person", "at": self._now(),
            "txn": 0 if not commit.txn else int(commit.txn.get("id", 0) or 0),
            "state_hash_after": self.s.current_hash(),
        }  # fmt: skip
        if login:
            picked["login"] = login
        idx["picked"] = picked
        _write(self._folder(idx["set"]) / "index.json", idx)
        log = getattr(self.s, "_log", None)
        if log is not None:
            log.append("variant_picked", set=idx["set"], id=row["id"], moved=len(poses), txn=picked["txn"])
        return {
            **base, "applied": True, "txn_state": "committed", "plan_recorded": recorded,
            "hard_before": commit.hard_before, "hard_after": commit.hard_after,
        }  # fmt: skip

    def _record_plan(self, idx: Mapping[str, Any], v: Mapping[str, Any]) -> bool:
        """After the commit: the variant's cluster bodies, statuses and the copper its steps put parts onto
        (``progress.on_copper``) go into the plan file, when the plan is still the one the set was made on.
        Only with the assembly lock held."""
        bodies, statuses = v.get("bodies") or {}, v.get("statuses") or {}
        on_copper: Mapping[str, Any] = v.get("on_copper") or {}
        if not bodies and not statuses and not on_copper:
            return True
        store = self.asm._store_for()  # pyright: ignore[reportPrivateUsage]
        doc = store.read()
        if doc is None or str(doc.get("plan_hash") or "") != str(idx["base"].get("plan_hash") or ""):
            return False
        prog = doc.setdefault("progress", {})
        if bodies:
            prog.setdefault("bodies", {}).update(copy.deepcopy(bodies))
        if on_copper:
            rec: dict[str, Any] = prog.setdefault("on_copper", {})
            for key, entry in sorted(on_copper.items()):
                if entry is None:
                    rec.pop(key, None)
                else:
                    rec[key] = copy.deepcopy(entry)
            if not rec:
                del prog["on_copper"]
        for c in doc["clusters"]:
            if c["id"] in statuses:
                c["status"] = statuses[c["id"]]
        store.write(doc)
        return True

    def _now(self) -> str:
        return _utc()


def fab_spec(snap: Any) -> str | None:
    """The fab profile the session lints with, as the path or name the router loads (None: the default)."""
    proj = snap.intent.get("project") if hasattr(snap.intent, "get") else None
    spec = proj.get("fab_profile") if isinstance(proj, Mapping) else None
    return spec if isinstance(spec, str) else None


def _utc() -> str:
    import datetime as _dt

    return _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _route_note(exc: Exception) -> str:
    """A fixed, path-free reason for a full route that did not happen."""
    if isinstance(exc, PreviewError):
        return "the full route failed: the scratch copy could not be made"
    if isinstance(exc, PipelineError):
        return "the full route failed: the router refused this board or plan"
    if isinstance(exc, OSError):
        return "the full route failed: a scratch file could not be written"
    return "the full route failed: the board copy could not be read"


_PATH_RE: Final = re.compile(r"(?:[A-Za-z]:)?[\\/][^\s'\"]*|\b[\w.-]+[\\/][^\s'\"]*")


def _reason(exc: Exception) -> str:
    """The original reason for a failed full route, with file paths removed and cut short."""
    return _PATH_RE.sub("<path>", str(exc))[:300]


def _failed_job(job: Any, scope: str) -> JsonDict | None:
    """The last variants job of ``scope`` when it failed: what it was (``run``, ``route``) and its error, with
    the details the refusal gave (``kept``, ``parts``, ``reason``)."""
    if job is None or job.status != "failed" or not job.meta.get("variants"):
        return None
    if job.meta.get("scope", vplan.BOARD) != scope:
        return None
    err = dict(job.error or {})
    out: JsonDict = {
        "job": job.id,
        "what": str(job.meta["variants"]) if isinstance(job.meta["variants"], str) else "run",
        "code": str(err.get("code") or "failed"),
        "message": str(err.get("message") or ""),
    }
    if isinstance(err.get("details"), Mapping):
        out["details"] = err["details"]
    return out


def _failed_info(r: RunResult) -> JsonDict:
    zero: JsonDict = {"hard": 0, "hard_mag": 0.0, "soft": 0.0, "by_rule": {}}
    return {
        "moves_hash": vids.moves_hash([]),
        "score": zero,
        "metrics": {
            "moved": 0, "spread_ratio": 0.0, "hpwl_mm": 0.0, "rudy_peak": 0.0, "rudy_overflow_tiles": 0,
            "coarse": {"open": 0, "connections": 0}, "route": None,
        },
    }  # fmt: skip


def _table_row(row: Mapping[str, Any], error: str | None = None) -> JsonDict:
    """A rank-table row for a reader: rank quantities, no detail (a full route made after the set is in the
    row's ``metrics.route``, written by the route job). A failed row has no numbers (``None``, so it is
    neither read as clean nor sorted first) and carries ``error``, why it did not finish."""
    sc, m = row["score"], row["metrics"]
    out: JsonDict = {
        "id": row["id"], "rank": row["rank"], "label": row["label"], "strategy": row["strategy"],
        "status": row["status"], "hard": sc["hard"], "hard_mag": sc["hard_mag"], "soft": sc["soft"],
        "moved": m["moved"], "coarse_open": m["coarse"]["open"], "basis": row["rank_basis"],
    }  # fmt: skip
    if row["status"] == "failed":
        out.update(hard=None, hard_mag=None, soft=None, moved=None, coarse_open=None)
        if error:
            out["error"] = error
        return out
    r = m.get("route")
    if r is not None:
        out["route"] = {
            "completion": r["completion"], "vias": r["vias"], "open": r["open"],
            "force_closed": r.get("force_closed", 0),
        }  # fmt: skip
    return out


def _route_view(route: Mapping[str, Any], stale: bool) -> JsonDict:
    """The routing preview in a reader's size: coarse numbers, the full route's counts (tracks stay in the
    document: ``GET variants/<id>/route``)."""
    full = route.get("full")
    out: JsonDict = {"coarse": route["coarse"], "stale": stale, "full": None}
    if full is not None:
        out["full"] = {
            "completion": full["completion"], "vias": len(full["vias"]), "open": len(full["open"]),
            "length_mm": full["length_mm"], "tracks": len(full["tracks"]) + int(full.get("more", 0)),
            "force_closed": full.get("force_closed", []),
            "force_closed_more": int(full.get("force_closed_more", 0)),
            "needs_sim": full.get("needs_sim", []),
            "needs_sim_more": int(full.get("needs_sim_more", 0)),
        }  # fmt: skip
    return out


__all__ = [
    "MemBackend",
    "Refusal",
    "RunResult",
    "Start",
    "VariantService",
    "compute_runs",
    "terminate_workers",
    "hooks_for",
    "prepare_scope",
    "run_one",
    "worker_count",
]
