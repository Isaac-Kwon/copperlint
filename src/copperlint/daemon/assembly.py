"""Daemon adapter of the assembly runner: plan file store, board session access, the ``auto`` job, paging.

One ``AssemblyService`` per board session. It holds the engine (``copperlint.assembling``), runs it with a
``Backend`` that reads the board through the session's snapshot and writes it through the session's step
gate (one KiCad commit per applied step), and keeps the plan file under ``copperlint/`` next to the intent.

Locking: every write, and the job thread (an ``auto`` run holds it for the whole run), takes ``lock``. Reads
(summary, plan, cluster, proposal, shapes) never take it: they run on an engine of their own over the last
saved plan file (read under the store's lock), so the window and the flow are answered while a run works.
"""

from __future__ import annotations

import datetime as _dt
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from copperlint.assembling import Assembler, AssemblyError, Commit, Pose, Snapshot
from copperlint.daemon import readviews as rv
from copperlint.daemon.assembly_store import PlanStore
from copperlint.daemon.errors import ServiceError
from copperlint.intent.assembly import model

if TYPE_CHECKING:
    from copperlint.daemon.board import BoardSession
    from copperlint.daemon.jobs import Job

JsonDict = dict[str, Any]
PAGE_ROWS: Final = 20
PAGE_CHARS: Final = 5500
CARD_BYTES: Final = 1500
"""The card's size budget (``copperlint.assembling.CARD_BUDGET``)."""
JOIN_GRACE_S: Final = 0.05
CARD_WAIT_S: Final = 2.0
"""How long ``get_assembly`` waits for a card to be prepared before answering ``preparing`` (heuristic)."""
PREPARE_WAIT_S: Final = 55.0
"""The longest a write waits for a card being prepared (or for another write) before it answers
``assembly_busy``: the MCP tools' wait ceiling (``assembly_step`` takes ``wait_s`` up to 55 s)."""
WAIT_SLICE_S: Final = 0.2
"""A waiting write looks at the job and at the caller's ``should_yield`` this often."""
CLOSE_WAIT_S: Final = 40.0
"""How long closing the session waits for a cancelled run, or a single step, to end the step in hand
(heuristic: a floor settle is capped at 30 s, plus a margin)."""
CHAT_ACTOR_PREFIX: Final = "agent:chat-"
READ_KINDS: Final = ("summary", "plan", "cluster", "proposal", "ties")
TIE_ROWS: Final = 60
"""Most tie rows on one page (the page also stops at ``PAGE_CHARS``)."""


def to_service_error(exc: AssemblyError) -> ServiceError:
    return ServiceError(exc.code, exc.message, details=exc.details, retryable=exc.retryable)


def _plan_key(doc: Mapping[str, Any] | None) -> Any:
    """What tells two reads of the plan file apart: its ``plan_hash``, else the whole document."""
    if doc is None:
        return None
    return doc.get("plan_hash") or doc


def _size(x: Any) -> int:
    import json

    return len(json.dumps(x, separators=(",", ":"), ensure_ascii=False))


class SessionBackend:
    """The engine's view of one board session for one actor."""

    def __init__(self, session: BoardSession, actor: str, store: PlanStore) -> None:
        self.s = session
        self.actor = actor
        self.store = store
        self.stop_on_halt = False
        """Set by an ``auto`` run: a pause or an escalation ends the run instead of failing the step."""
        self.halted: str | None = None
        self.last_read: dict[str, Any] | None = None
        """The plan document the engine read last (for the review the service shows)."""
        self.last_written: dict[str, Any] | None = None

    def snapshot(self) -> Snapshot:
        return self.s.assembly_snapshot()

    def read_plan(self) -> dict[str, Any] | None:
        self.last_read = self.store.read()
        return self.last_read

    def write_plan(self, doc: dict[str, Any]) -> None:
        self.store.write(doc)
        self.last_written = doc

    def plan_path(self) -> str:
        return str(self.store.path)

    def commit(
        self, poses: Mapping[int, Pose], label: str, release: Sequence[int], expected_state: str
    ) -> Commit:
        try:
            return self.s.assembly_commit(poses, label, release, expected_state, self.actor)
        except ServiceError as exc:
            if not self.stop_on_halt or exc.code not in ("escalated", "paused"):
                raise
            self.halted = exc.code  # the run sees it before its next step and stops; nothing was applied
            return Commit(False, None, None, 0)

    def now(self) -> str | None:
        return _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class AssemblyService:
    def __init__(self, session: BoardSession) -> None:
        self.s = session
        self.lock = threading.RLock()
        """The writer engine and every write; the job thread holds it while the job runs."""
        self._asm: Assembler | None = None
        self._store: PlanStore | None = None
        self._store_guard = threading.Lock()
        self._guard = threading.Lock()
        """Starting a job: at most one assembly job per session."""
        self._job: Job | None = None
        self._thread: threading.Thread | None = None
        self._draft: tuple[str, Mapping[str, Any] | None] | None = None
        """The last proposer draft, by its hash (for the member lists of the proposal rows)."""

    # ------------------------------------------------------------------ plumbing

    def _store_for(self) -> PlanStore:
        with self._store_guard:
            if self._store is None:
                path = self.s.assembly_plan_path()
                if path is None:
                    raise ServiceError("unavailable", "the session has no project folder for the plan file")
                self._store = PlanStore(Path(path))
            return self._store

    def plan_doc(self) -> dict[str, Any] | None:
        """The last saved plan document (under the store's lock: never while the runner replaces it)."""
        return self._store_for().read()

    def _engine(self, actor: str) -> Assembler:
        """The writer engine (keeps the prepared step between calls). Only with ``lock`` held."""
        backend = SessionBackend(self.s, actor, self._store_for())
        if self._asm is None:
            self._asm = Assembler(backend)
        self._asm.backend = backend
        return self._asm

    def _reader(self, actor: str) -> tuple[Assembler, SessionBackend]:
        """A fresh engine for one read: it shares nothing with the writer, so it needs no ``lock``."""
        backend = SessionBackend(self.s, actor, self._store_for())
        return Assembler(backend), backend

    def _read_consistent(self, actor: str, read: Callable[[Assembler, SessionBackend], JsonDict]) -> JsonDict:
        """Run ``read`` on a fresh engine; the engine snapshots the board and then reads the plan, so the
        plan is read once more afterwards and the read is repeated once when it changed meanwhile."""
        out: JsonDict = {}
        for attempt in (0, 1):
            asm, backend = self._reader(actor)
            out = read(asm, backend)
            if attempt == 1 or _plan_key(backend.last_read) == _plan_key(self._store_for().read()):
                break
        return out

    def _running(self) -> bool:
        job, thread = self._job, self._thread
        if job is None or job.status not in ("queued", "running"):
            return False
        if thread is not None and thread.ident is not None and not thread.is_alive():
            # the thread is gone; it ends every job it runs, so a job still marked running lost its result
            if job.status in ("queued", "running"):
                self.s._jobs.update(  # pyright: ignore[reportPrivateUsage]
                    job,
                    "failed",
                    error={"code": "internal", "message": "the assembly job ended without a result"},
                )
                self._emit_job(job)
            return False
        return True

    def plan_path(self) -> Path:
        return self._store_for().path

    def _emit(self, asm: Assembler) -> None:
        try:
            sm = asm.summary()
        except AssemblyError:
            return
        emit = getattr(self.s, "_emit", None)
        if emit is not None:
            emit(
                "assembly",
                plan_hash=sm["plan_hash"],
                current=sm["current"],
                counts=sm["counts"],
                needs_person=asm.needs_person(),
            )

    def _emit_job(self, job: Job) -> None:
        emit = getattr(self.s, "_emit", None)
        if emit is not None:
            extra = {"prepare": True} if job.meta.get("prepare") else {}
            emit("job", job=job.id, kind="assembly", status=job.status, **extra)

    # ------------------------------------------------------------------ reads

    def get(
        self,
        kind: str,
        cluster: str | None,
        cursor: str | None,
        actor: str,
        *,
        compact: bool = False,
        ids: bool = False,
    ) -> JsonDict:
        try:
            if kind == "card":
                return self.fill_card_packages(self._card(actor))
            if kind not in READ_KINDS:
                raise ServiceError(
                    "invalid_arguments", f"kind must be card or one of {', '.join(READ_KINDS)}"
                )

            def read(asm: Assembler, backend: SessionBackend) -> JsonDict:
                if kind == "summary":
                    out = asm.summary()
                    out["review"] = model.review_view(backend.last_read)
                    return out
                if kind == "plan":
                    head, rows = asm.plan_rows()
                    head["review"] = model.review_view(backend.last_read)
                    if compact:
                        self._label_rows(rows, backend.last_read)
                    return self._page("plan", None, head, rows, cursor, head["plan_hash"], first_only=True)
                if kind == "cluster":
                    assert cluster is not None
                    view = asm.cluster_view(cluster)
                    return self._cluster_page(view, cluster, cursor, ids) if compact else view
                if kind == "ties":
                    return self._ties_page(backend, cursor)
                head, rows, diff = asm.proposal()
                if compact:
                    self._label_rows(rows, self._draft_doc(backend, head["draft_hash"]))
                out = self._page("proposal", None, head, rows, cursor, head["draft_hash"], first_only=False)
                if cursor is None:
                    out["diff"] = {
                        "added": diff["added"][:20],
                        "removed": diff["removed"][:20],
                        "changed": diff["changed"][:20],
                    }
                return out

            return self._read_consistent(actor, read)
        except AssemblyError as exc:
            raise to_service_error(exc) from exc

    def _page(
        self, kind: str, cluster: str | None, head: JsonDict, rows: list[JsonDict], cursor: str | None,
        version: str, *, first_only: bool, key: str = "clusters", rows_per: int = PAGE_ROWS,
    ) -> JsonDict:  # fmt: skip
        tag = version[7:15] if version.startswith("sha256:") else version[:8]
        offset = 0
        if cursor:
            # a1.<kind>.<tag>.<offset>; a cluster kind carries the cluster id, which may hold dots
            pre, _, rest = cursor.partition(".")
            mid = rest.rsplit(".", 2)
            parts = [pre, *mid]
            if len(parts) != 4 or parts[0] != "a1" or parts[1] != kind or not parts[3].isdigit():
                raise ServiceError("cursor_invalid", "not a cursor of this tool and kind")
            if parts[2] != tag:
                raise ServiceError("cursor_expired", "the plan changed; ask for the first page")
            offset = int(parts[3])
        total = len(rows)
        n = rows_per
        while True:
            chunk = rows[offset : offset + n]
            end = offset + len(chunk)
            page = {
                "total": total, "returned": len(chunk),
                "next_cursor": f"a1.{kind}.{tag}.{end}" if end < total else None,
            }  # fmt: skip
            out: JsonDict = {"kind": kind.split(":")[0], key: chunk, "page": page}
            if offset == 0:
                out = {**head, **out}
            else:
                out = {"kind": kind.split(":")[0], "plan_hash": head.get("plan_hash"),
                       "state_hash": head.get("state_hash"), key: chunk, "page": page}  # fmt: skip
            if _size(out) <= PAGE_CHARS or n <= 1:
                return out
            n = max(1, n // 2)

    # ------------------------------------------------------------------ compact read views

    def _names(self) -> dict[str, str]:
        return rv.sheet_label_names(self.s.planner_inputs().static)

    def _label_rows(self, rows: list[JsonDict], doc: Mapping[str, Any] | None) -> None:
        """Give plan and proposal rows a readable label (sheet blocks by the sheet's name) and their own
        members as refs: at most ``MEMBER_REFS`` of them and ``members_more`` for the rest."""
        names = self._names()
        by_id: dict[str, Mapping[str, Any]] = {}
        for c in (doc or {}).get("clusters", ()):
            by_id[str(c.get("id"))] = c
        for r in rows:
            c = by_id.get(str(r["id"]))
            if c is None:
                continue
            label = str(c.get("label", ""))
            r["label"] = rv.display_label(label, names)
            refs = sorted((str(m.get("ref", "")) for m in c.get("members", ())), key=rv._ref_key)  # pyright: ignore[reportPrivateUsage]
            r["members"] = refs[: rv.MEMBER_REFS]
            if len(refs) > rv.MEMBER_REFS:
                r["members_more"] = len(refs) - rv.MEMBER_REFS

    def _draft_doc(self, backend: SessionBackend, draft_hash: str) -> Mapping[str, Any] | None:
        """The proposer's draft, for the member lists of the proposal rows. Kept for the last draft hash, so
        the pages of one proposal compute it once more at most."""
        hit = self._draft
        if hit is not None and hit[0] == draft_hash:
            return hit[1]
        from copperlint.intent.assembly.params import from_doc as params_from_doc
        from copperlint.intent.assembly.propose import propose_plan
        from copperlint.solver.place.geom import outline_box

        snap = backend.snapshot()
        old = backend.store.read()
        params = params_from_doc((old or {}).get("params"))
        draft = propose_plan(
            snap.static, snap.facts, snap.intent, params, outline_box(snap.placement.outline),
            board_file=snap.board_file, at=backend.now(),
        )  # fmt: skip
        doc = model.normalize(draft.doc, snap.static)
        if doc.get("plan_hash") == draft_hash:  # a draft of another state is used once, never kept
            self._draft = (draft_hash, doc)
        return doc

    def _cluster_page(self, view: JsonDict, cid: str, cursor: str | None, ids: bool) -> JsonDict:
        """One cluster, its members as compact rows (``ref``, ``sid``, and the tie, via and slack when set)
        in pages. The full symbol path of a member is ``id`` and is left out (``get_assembly ids``)."""
        members = view.pop("members")
        rows: list[JsonDict] = []
        for m in members:
            row: JsonDict = {"ref": m["ref"], "sid": rv.short_id(str(m["id"]))}
            if ids:
                row["id"] = m["id"]
            for k in ("tie", "via", "slack_mm"):
                if m.get(k) is not None:
                    row[k] = m[k]
            rows.append(row)
        names = self._names()
        cl = view["cluster"]
        sheet = rv.sheet_name_of(str(cl["label"]), names)
        cl["label"] = rv.display_label(str(cl["label"]), names)
        if sheet:
            cl["sheet"] = sheet
        return self._page(
            f"cluster:{cid}", None, view, rows, cursor, str(view["plan_hash"]),
            first_only=False, key="members", rows_per=200,
        )  # fmt: skip

    def _ties_page(self, backend: SessionBackend, cursor: str | None) -> JsonDict:
        """The proposer's schematic-based ties (``basis: schematic``): which part a placement rule binds to
        which seed, however the board is placed now. Lost ties name the seed the part went to."""
        from copperlint.intent.assembly.params import from_doc as params_from_doc
        from copperlint.intent.assembly.ties import derive_ties

        snap = backend.snapshot()
        old = backend.store.read()
        ts = derive_ties(snap.static, snap.facts, snap.intent, params_from_doc((old or {}).get("params")))
        fps = snap.static.footprints
        rows: list[JsonDict] = []
        for t in (*ts.ties, *ts.lost):
            row: JsonDict = {"sat": fps[t.sat].ref, "seed": fps[t.seed].ref, "rule": t.rule, "via": t.via}
            if t.lost:
                row["lost"] = True
                if t.to is not None:
                    row["to"] = fps[t.to].ref
            rows.append(row)
        rows.sort(
            key=lambda r: (r["rule"], rv._ref_key(r["seed"]), rv._ref_key(r["sat"]), r.get("lost", False))
        )  # pyright: ignore[reportPrivateUsage]
        head: JsonDict = {
            "kind": "ties", "plan_hash": model.plan_hash(old) if old else None, "state_hash": snap.state_hash,
            "basis": "schematic", "notes": [n[:120] for n in ts.notes[:3]],
        }  # fmt: skip
        return self._page(
            "ties", None, head, rows, cursor, snap.state_hash, first_only=False, key="ties", rows_per=TIE_ROWS
        )

    def fill_card_packages(self, out: JsonDict) -> JsonDict:
        """The card builder reads the package of a member from the footprint, which has none; the facts
        know it. Fill ``unknown`` from the facts (the card is built in ``copperlint.assembling``). A
        failure here (the board busy, the session gone) leaves the card as it is: the step it reports has
        already happened. The card stays within its size budget."""
        try:
            return self._fill_card_packages(out)
        except Exception:  # noqa: BLE001 - never lose a committed step's card over a label
            return out

    def _fill_card_packages(self, out: JsonDict) -> JsonDict:
        card = out.get("card") if out.get("kind") == "step" else out
        cl = card.get("cluster") if isinstance(card, dict) else None
        if not isinstance(cl, dict) or not cl.get("members"):
            return out
        inputs = self.s.planner_inputs()
        key_of: dict[str, list[str]] = {}
        for fp in inputs.static.footprints:
            key_of.setdefault(fp.ref, []).append(fp.key)
        pkg = {
            str(c["id"]): str(c.get("package_class", ""))
            for c in inputs.facts.get("components", ())
            if isinstance(c, Mapping) and c.get("id")
        }
        for m in cl["members"]:
            keys = key_of.get(str(m[0]), [])
            if len(m) >= 3 and m[2] == "unknown" and len(keys) == 1 and pkg.get(keys[0]):
                m[2] = pkg[keys[0]][:12]
        while _size(card) > CARD_BYTES and cl["members"]:
            cl["members"].pop()
            cl["more"] = int(cl.get("more", 0)) + 1
        return out

    # ------------------------------------------------------------------ waiting

    def _busy(self, job: Job | None = None) -> ServiceError:
        job = job if job is not None else self._job
        preparing = job is not None and bool(job.meta.get("prepare"))
        return ServiceError(
            "assembly_busy",
            "a card is being prepared; try again in a moment" if preparing else "an assembly job is running",
            retryable=True, details={"job": job.id if job is not None else None},
        )  # fmt: skip

    def _wait_prepare(self, should_yield: Callable[[], bool] | None, deadline: float) -> None:
        """A card being prepared is not a reason to refuse a write: it ends on its own, so wait for it, up
        to ``deadline`` (monotonic) or until the caller should yield; then ``assembly_busy`` with the job
        (retryable)."""
        while True:
            job, thread = self._job, self._thread
            if job is None or not job.meta.get("prepare") or not self._running():
                return
            left = deadline - time.monotonic()
            if left <= 0 or (should_yield is not None and should_yield()):
                raise self._busy(job)
            if thread is not None:
                thread.join(min(WAIT_SLICE_S, left))
            else:
                time.sleep(min(WAIT_SLICE_S, left))

    @contextmanager
    def _writing(self, should_yield: Callable[[], bool] | None, deadline: float) -> Iterator[None]:
        """Hold ``lock`` for one write: after a card being prepared (waited for), never during a run
        (``assembly_busy`` at once), and for no longer than ``deadline`` behind another write."""
        while True:
            self._wait_prepare(should_yield, deadline)
            if self._running():
                raise self._busy()
            if self.lock.acquire(timeout=WAIT_SLICE_S):
                break
            if time.monotonic() >= deadline or (should_yield is not None and should_yield()):
                raise self._busy()
        try:
            yield
        finally:
            self.lock.release()

    def cancel(self, wait_s: float = CLOSE_WAIT_S) -> None:
        """Stop a running job before its next step (the session is closing); wait a moment for it."""
        job, thread = self._job, self._thread
        if job is None or not self._running():
            return
        job.cancel.set()
        if thread is not None and thread.ident is not None:
            thread.join(wait_s)

    # ------------------------------------------------------------------ writes

    def step(
        self,
        args: Mapping[str, Any],
        actor: str,
        source: str | None,
        on_step: Callable[[], None] | None = None,
        should_yield: Callable[[], bool] | None = None,
    ) -> JsonDict:
        """Answer the current step. ``source``: ``model`` (default for agents), ``policy`` (the default
        policy's pick; only the chat harness's own MCP sessions, ``agent:chat-*``, or a person may send it, so
        no other agent can avoid ``needs_person``) or ``person`` (``human:*`` only). ``on_step`` is called
        once per step an ``auto`` run takes (the MCP session counts them against its step budget).
        ``should_yield``: true when the caller wants its answer now (an MCP call that is cancelled or has
        another call queued); a wait for a card being prepared then ends with ``assembly_busy``."""
        answer = str(args["answer"])
        if source is None:
            source = "person" if actor.startswith("human:") else "model"
        if source not in ("model", "policy", "person"):
            raise ServiceError("invalid_arguments", "source must be model, policy or person")
        if actor.startswith("agent:") and (
            source == "person" or (source == "policy" and not actor.startswith(CHAT_ACTOR_PREFIX))
        ):
            raise ServiceError(
                "forbidden",
                f"source {source} is not for this client; answer with source model"
                if source == "policy"
                else "only a person answers with source person",
                http_status=403,
            )
        deadline = time.monotonic() + PREPARE_WAIT_S
        try:
            if answer == "auto":
                return self._auto(args, actor, on_step, lambda: self._wait_prepare(should_yield, deadline))
            with self._writing(should_yield, deadline):
                asm = self._engine(actor)
                out = asm.answer(
                    str(args["step_id"]), answer, index=args.get("index"), seed=args.get("seed"),
                    into=args.get("into"), source=source,
                )  # fmt: skip
                self._emit(asm)
                return self.fill_card_packages({"kind": "step", **out})
        except AssemblyError as exc:
            raise to_service_error(exc) from exc

    def _launch(
        self,
        actor: str,
        wait_s: float,
        body: Callable[[Any], tuple[str, JsonDict]],
        wait_prepare: Callable[[], None] | None = None,
        **meta: Any,
    ) -> Job:
        """Run ``body(job)`` as an ``assembly`` job on its own thread and wait up to ``wait_s`` for it. The
        thread takes ``self.lock`` itself, so the caller must not hold it. ``body`` returns the final status
        (``done`` or ``cancelled``) and the job result; an error ends the job ``failed``. Another job running
        is ``assembly_busy``, except a card being prepared when ``wait_prepare`` is given: that waits for it
        (and raises ``assembly_busy`` itself when the wait runs out)."""
        reg = self.s._jobs  # pyright: ignore[reportPrivateUsage]
        while True:
            with self._guard:
                if not self._running():
                    job = reg.new("assembly", self.s.sid, actor=actor, **meta)
                    reg.update(job, "running")
                    self._emit_job(job)  # before the thread can end it: the window shows the job line
                    thread = threading.Thread(
                        target=self._work, args=(job, body), daemon=True, name=f"copperlint-assembly-{job.id}"
                    )
                    thread.start()
                    # the thread first: a reader that sees this job then sees its (started) thread, never
                    # the previous, dead one (``_running`` would mark the new job failed)
                    self._thread = thread
                    self._job = job
                    break
                current = self._job
                if wait_prepare is None or current is None or not current.meta.get("prepare"):
                    raise self._busy()
            wait_prepare()
        thread.join(max(0.0, wait_s) + JOIN_GRACE_S if wait_s > 0 else JOIN_GRACE_S)
        return job

    def _work(self, job: Job, body: Callable[[Any], tuple[str, JsonDict]]) -> None:
        reg = self.s._jobs  # pyright: ignore[reportPrivateUsage]
        try:
            with self.lock:
                status, result = body(job)
            reg.update(job, status, result=result)
        except (AssemblyError, ServiceError) as exc:
            reg.update(job, "failed", error={"code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001 - the job must end
            reg.update(job, "failed", error={"code": "internal", "message": str(exc)})
        finally:
            self._emit_job(job)

    def _auto(
        self,
        args: Mapping[str, Any],
        actor: str,
        on_step: Callable[[], None] | None,
        wait_prepare: Callable[[], None],
    ) -> JsonDict:
        """The default policy for up to ``max_steps`` steps, as a job. A cancel (``cancel_job``) stops it
        before its next step; every step already taken is one committed, undoable KiCad step and none is
        half applied."""
        max_steps = int(args.get("max_steps", 1))
        wait_s = float(args.get("wait_s", 25))
        holder: JsonDict = {}

        def body(job: Any) -> tuple[str, JsonDict]:
            asm = self._engine(actor)
            backend = asm.backend
            assert isinstance(backend, SessionBackend)
            backend.stop_on_halt = True

            def progress(p: dict[str, Any]) -> None:
                job.progress = p
                if on_step is not None:
                    on_step()

            res = asm.auto(
                max_steps, on_progress=progress,
                cancelled=lambda: job.cancel.is_set() or backend.halted is not None,
            )  # fmt: skip
            try:
                self._emit(asm)
                holder["card"] = asm.card()
            except (AssemblyError, ServiceError):
                if res.get("stopped") != "cancelled":
                    raise
                holder["card"] = {}  # cancelled as the session closes: the run's result stands without it
            if backend.halted is not None:  # the write guard stopped the run: hand over to a person
                res["stopped"] = backend.halted
                res["steps"] = max(0, int(res["steps"]) - 1)  # the refused step did not run
                res["rolled_back"] = max(0, int(res["rolled_back"]) - 1)
                res["needs_person"] = True
                holder["card"]["needs_person"] = True
                return "done", res
            return ("cancelled" if res.get("stopped") == "cancelled" else "done"), res

        job = self._launch(actor, wait_s, body, wait_prepare, max_steps=max_steps)
        if job.status in ("queued", "running"):
            return {"kind": "step", "step_id": None, "answer": "auto", "result": "running", "job": job.id,
                    "moved": 0}  # fmt: skip
        if job.status == "failed":
            err = job.error or {"code": "internal", "message": "failed"}
            raise ServiceError(err["code"], err["message"])
        res = job.result or {}
        result = (
            "committed" if res.get("committed") else ("rolled_back" if res.get("rolled_back") else "skipped")
        )
        card = holder.get("card") or {}
        return self.fill_card_packages(
            {"kind": "step", "step_id": res.get("last_step_id"), "answer": "auto", "result": result,
             "job": job.id, "moved": 0, "auto": res, "card": card, "plan_hash": card.get("plan_hash")}
        )  # fmt: skip

    # ------------------------------------------------------------------ the card

    def _card(self, actor: str) -> JsonDict:
        """The current card. Preparing a step can take seconds (a stage or floor solve), so it runs as a job:
        a card that is ready within ``CARD_WAIT_S`` is returned, else ``status: preparing`` with the job. A
        card whose step is already prepared for this board and plan (or one that needs no solve: no plan,
        blocked, done) is answered at once without a job, and a poll while a card is being prepared waits
        on that job instead of starting another (``get_job wait_s`` waits too)."""
        job, thread = self._job, self._thread
        if self._running():
            if job is not None and job.meta.get("prepare") and thread is not None:
                thread.join(CARD_WAIT_S)
            if self._running():
                return self._preparing()
        if not self.lock.acquire(timeout=CARD_WAIT_S):  # a write holds the engine
            return self._preparing()
        try:
            quick = self._quick_card(self._engine(actor))
        finally:
            self.lock.release()
        if quick is not None:
            quick.setdefault("job", None)
            return quick
        holder: JsonDict = {}

        def body(job: Any) -> tuple[str, JsonDict]:
            card = self._engine(actor).card()
            holder["card"] = card
            return "done", {"step_id": card.get("step_id"), "status": card.get("status")}

        try:
            job = self._launch(actor, CARD_WAIT_S, body, prepare=True)
        except ServiceError as exc:
            if exc.code != "assembly_busy":
                raise
            return self._preparing()  # another poll or a run started a job first
        if job.status in ("queued", "running"):
            return self._preparing()
        if job.status == "failed":
            err = job.error or {"code": "internal", "message": "failed"}
            raise ServiceError(err["code"], err["message"])
        out: JsonDict = holder["card"]
        out.setdefault("job", None)
        return out

    @staticmethod
    def _quick_card(asm: Assembler) -> JsonDict | None:
        """The card when it needs no solve: no plan, a blocked or finished run, or a step the engine has
        already prepared for this board state, plan hash, step and holds. ``None``: it must be prepared."""
        ctx = asm._load()  # pyright: ignore[reportPrivateUsage]
        if ctx is None:
            return asm.card()
        if asm._blocked(ctx) is None:  # pyright: ignore[reportPrivateUsage]
            nxt = asm._next(ctx.plan, ctx.doc)  # pyright: ignore[reportPrivateUsage]
            if nxt is not None:
                prep = asm._prep  # pyright: ignore[reportPrivateUsage]
                if prep is None:
                    return None
                prog = asm._prog(ctx.doc, ctx.plan)  # pyright: ignore[reportPrivateUsage]
                step_id = asm._step_id(prog, nxt[0], nxt[1].id if nxt[1] else None)[0]  # pyright: ignore[reportPrivateUsage]
                key = (ctx.snap.state_hash, ctx.plan.plan_hash, step_id, tuple(sorted(ctx.snap.frozen)))
                if prep.key != key:
                    return None
        return asm._card_of(ctx)  # pyright: ignore[reportPrivateUsage]

    def _preparing(self) -> JsonDict:
        """``status: preparing`` with the running job (``None`` while a write holds the engine: ask again)."""
        job = self._job if self._running() else None
        return {
            "kind": "card", "plan_hash": None, "state_hash": None, "step_id": None, "status": "preparing",
            "job": job.id if job is not None else None, "answers": [], "default": "",
            "needs_person": False, "time_capped": False, "attempt": 0, "note": "",
        }  # fmt: skip

    # ------------------------------------------------------------------ the plan

    def propose(
        self, args: Mapping[str, Any], actor: str, should_yield: Callable[[], bool] | None = None
    ) -> JsonDict:
        try:
            with self._writing(should_yield, time.monotonic() + PREPARE_WAIT_S):
                asm = self._engine(actor)
                backend = asm.backend
                assert isinstance(backend, SessionBackend)
                out = asm.propose(
                    start=args.get("start"), replace=bool(args.get("replace", False)),
                    ops=list(args.get("ops", [])), expected=args.get("expected_plan_hash"),
                    dry_run=bool(args.get("dry_run", False)),
                )  # fmt: skip
                out["review"] = self._review_of(backend, str(out.get("review") or "none"))
                if out["written"]:
                    self._emit(asm)
                return out
        except AssemblyError as exc:
            raise to_service_error(exc) from exc

    @staticmethod
    def _review_of(backend: SessionBackend, state: str) -> JsonDict:
        """``{state, by, at}`` of the plan a write left: the document written, else (a dry run, nothing to
        write) the one read when it still has this state, else the state alone."""
        if backend.last_written is not None:
            return model.review_view(backend.last_written)
        seen = model.review_view(backend.last_read)
        return seen if seen["state"] == state else {"state": state, "by": None, "at": None}

    def set_review(self, state: str, by: str, actor: str) -> JsonDict:
        try:
            with self._writing(None, time.monotonic() + PREPARE_WAIT_S):
                asm = self._engine(actor)
                backend = asm.backend
                assert isinstance(backend, SessionBackend)
                out = asm.set_review(state, by, actor.startswith("human:"))
                out["review"] = self._review_of(backend, str(out.get("review") or "none"))
                self._emit(asm)
                return out
        except AssemblyError as exc:
            raise to_service_error(exc) from exc

    def shapes(self, focus: str | None, actor: str) -> JsonDict:
        """Overlay polygons. ``focus`` a cluster id: its region (or the nearest ancestor's) and the bodies of
        it and its descendants (or else the body of the ancestor it was staged in), each shape tagged with
        ``cluster``; a region id: that region; anything else: no shape."""
        try:
            asm, backend = self._reader(actor)
            out = asm.shapes(None)
        except AssemblyError as exc:
            raise to_service_error(exc) from exc
        if focus is None:
            return out
        doc = backend.last_read or {}
        clusters = {str(c["id"]): c for c in doc.get("clusters") or []}
        regions = {str(r["id"]) for r in doc.get("regions") or []}
        shapes: list[JsonDict] = out["shapes"]
        if focus in clusters:
            region = None
            ancestors: list[str] = []
            cur = clusters.get(focus)
            while cur is not None:
                if region is None and cur.get("region"):
                    region = cur["region"]
                parent = cur.get("parent")
                if parent is not None:
                    ancestors.append(str(parent))
                cur = clusters.get(parent) if parent is not None else None
            below = {focus}
            grew = True
            while grew:
                more = {cid for cid, c in clusters.items() if c.get("parent") in below} - below
                grew = bool(more)
                below |= more
            bodies = {sh["id"] for sh in shapes if sh["kind"] == "body"}
            want = bodies & below or {next((a for a in ancestors if a in bodies), "")}
            keep = [
                {**sh, "cluster": focus}
                for sh in shapes
                if (sh["kind"] == "region" and sh["id"] == region)
                or (sh["kind"] == "body" and sh["id"] in want)
            ]
        else:  # a region id; anything else (``loose``, the fill step) has no shape
            keep = [sh for sh in shapes if sh["kind"] == "region" and sh["id"] == focus and focus in regions]
        return {**out, "shapes": keep}


def plan_hash_of(doc: Mapping[str, Any]) -> str:
    return model.plan_hash(doc)
