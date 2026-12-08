"""Daemon adapter of the assembly runner: plan file store, board session access, the ``auto`` job, paging.

One ``AssemblyService`` per board session. It holds the engine (``copperlint.assembling``), runs it with a
``Backend`` that reads the board through the session's snapshot and writes it through the session's step
gate (one KiCad commit per applied step), and keeps the plan file under ``copperlint/`` next to the intent.
"""

from __future__ import annotations

import datetime as _dt
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from copperlint.assembling import Assembler, AssemblyError, Commit, Pose, Snapshot
from copperlint.daemon.assembly_store import PlanStore
from copperlint.daemon.errors import ServiceError
from copperlint.intent.assembly import model

if TYPE_CHECKING:
    from copperlint.daemon.board import BoardSession

JsonDict = dict[str, Any]
PAGE_ROWS: Final = 20
PAGE_CHARS: Final = 5500
JOIN_GRACE_S: Final = 0.05
CARD_WAIT_S: Final = 2.0
"""How long ``get_assembly`` waits for a card to be prepared before answering ``preparing`` (heuristic)."""
PREPARE_JOIN_S: Final = 120.0
CHAT_ACTOR_PREFIX: Final = "agent:chat-"


def to_service_error(exc: AssemblyError) -> ServiceError:
    return ServiceError(exc.code, exc.message, details=exc.details, retryable=exc.retryable)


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

    def snapshot(self) -> Snapshot:
        return self.s.assembly_snapshot()

    def read_plan(self) -> dict[str, Any] | None:
        return self.store.read()

    def write_plan(self, doc: dict[str, Any]) -> None:
        self.store.write(doc)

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
        self._asm: Assembler | None = None
        self._store: PlanStore | None = None
        self._guard = threading.Lock()
        self._job: Any = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ plumbing

    def _store_for(self) -> PlanStore:
        if self._store is None:
            path = self.s.assembly_plan_path()
            if path is None:
                raise ServiceError("unavailable", "the session has no project folder for the plan file")
            self._store = PlanStore(Path(path))
        return self._store

    def plan_doc(self) -> dict[str, Any] | None:
        return self._store_for().read()

    def _engine(self, actor: str) -> Assembler:
        backend = SessionBackend(self.s, actor, self._store_for())
        if self._asm is None:
            self._asm = Assembler(backend)
        self._asm.backend = backend
        return self._asm

    def _running(self) -> bool:
        return self._job is not None and self._job.status in ("queued", "running")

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

    # ------------------------------------------------------------------ reads

    def get(self, kind: str, cluster: str | None, cursor: str | None, actor: str) -> JsonDict:
        try:
            if kind == "card":
                return self._card(actor)
            with self.lock:
                asm = self._engine(actor)
                if kind == "summary":
                    return asm.summary()
                if kind == "plan":
                    head, rows = asm.plan_rows()
                    return self._page("plan", None, head, rows, cursor, head["plan_hash"], first_only=True)
                if kind == "cluster":
                    assert cluster is not None
                    return asm.cluster_view(cluster)
                head, rows, diff = asm.proposal()
                out = self._page("proposal", None, head, rows, cursor, head["draft_hash"], first_only=False)
                if cursor is None:
                    out["diff"] = {
                        "added": diff["added"][:20],
                        "removed": diff["removed"][:20],
                        "changed": diff["changed"][:20],
                    }
                return out
        except AssemblyError as exc:
            raise to_service_error(exc) from exc

    def _page(
        self, kind: str, cluster: str | None, head: JsonDict, rows: list[JsonDict], cursor: str | None,
        version: str, *, first_only: bool,
    ) -> JsonDict:  # fmt: skip
        tag = version[7:15] if version.startswith("sha256:") else version[:8]
        offset = 0
        if cursor:
            parts = cursor.split(".")
            if len(parts) != 4 or parts[0] != "a1" or parts[1] != kind or not parts[3].isdigit():
                raise ServiceError("cursor_invalid", "not a cursor of this tool and kind")
            if parts[2] != tag:
                raise ServiceError("cursor_expired", "the plan changed; ask for the first page")
            offset = int(parts[3])
        total = len(rows)
        n = PAGE_ROWS
        while True:
            chunk = rows[offset : offset + n]
            end = offset + len(chunk)
            page = {
                "total": total, "returned": len(chunk),
                "next_cursor": f"a1.{kind}.{tag}.{end}" if end < total else None,
            }  # fmt: skip
            out: JsonDict = {"kind": kind, "clusters": chunk, "page": page}
            if offset == 0:
                out = {**head, **out}
            else:
                out = {"kind": kind, "plan_hash": head.get("plan_hash"), "state_hash": head.get("state_hash"),
                       "clusters": chunk, "page": page}  # fmt: skip
            if _size(out) <= PAGE_CHARS or n <= 1:
                return out
            n = max(1, n // 2)

    # ------------------------------------------------------------------ writes

    def step(
        self,
        args: Mapping[str, Any],
        actor: str,
        source: str | None,
        on_step: Callable[[], None] | None = None,
    ) -> JsonDict:
        """Answer the current step. ``source``: ``model`` (default for agents), ``policy`` (the default
        policy's pick; only the chat harness's own MCP sessions, ``agent:chat-*``, or a person may send it, so
        no other agent can avoid ``needs_person``) or ``person`` (``human:*`` only). ``on_step`` is called
        once per step an ``auto`` run takes (the MCP session counts them against its step budget)."""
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
        self._wait_prepare()
        try:
            if answer == "auto":
                return self._auto(args, actor, on_step)
            if self._running():
                raise self._busy()
            with self.lock:
                asm = self._engine(actor)
                out = asm.answer(
                    str(args["step_id"]), answer, index=args.get("index"), seed=args.get("seed"),
                    into=args.get("into"), source=source,
                )  # fmt: skip
                self._emit(asm)
                return {"kind": "step", **out}
        except AssemblyError as exc:
            raise to_service_error(exc) from exc

    def _wait_prepare(self) -> None:
        """A card still being prepared is not a reason to refuse a write: wait for it (it ends on its own)."""
        job, thread = self._job, self._thread
        if job is not None and job.meta.get("prepare") and thread is not None and self._running():
            thread.join(PREPARE_JOIN_S)

    def _busy(self) -> ServiceError:
        return ServiceError(
            "assembly_busy", "an assembly job is running", retryable=True,
            details={"job": self._job.id if self._job is not None else None},
        )  # fmt: skip

    def _launch(
        self, actor: str, wait_s: float, body: Callable[[Any], tuple[str, JsonDict]], **meta: Any
    ) -> Any:
        """Run ``body(job)`` as an ``assembly`` job on its own thread and wait up to ``wait_s`` for it. The
        thread takes ``self.lock`` itself, so the caller must not hold it. ``body`` returns the final status
        (``done`` or ``cancelled``) and the job result; an error ends the job ``failed``."""
        reg = self.s._jobs  # pyright: ignore[reportPrivateUsage]
        with self._guard:
            if self._running():
                raise self._busy()
            job = reg.new("assembly", self.s.sid, actor=actor, **meta)
            self._job = job
            reg.update(job, "running")

            def work() -> None:
                try:
                    with self.lock:
                        status, result = body(job)
                    reg.update(job, status, result=result)
                except (AssemblyError, ServiceError) as exc:
                    reg.update(job, "failed", error={"code": exc.code, "message": exc.message})
                except Exception as exc:  # noqa: BLE001 - the job must end
                    reg.update(job, "failed", error={"code": "internal", "message": str(exc)})
                finally:
                    emit = getattr(self.s, "_emit", None)
                    if emit is not None:
                        emit("job", job=job.id, kind="assembly", status=job.status)

            thread = threading.Thread(target=work, daemon=True, name=f"copperlint-assembly-{job.id}")
            self._thread = thread
            thread.start()
        thread.join(max(0.0, wait_s) + JOIN_GRACE_S if wait_s > 0 else JOIN_GRACE_S)
        return job

    def _auto(self, args: Mapping[str, Any], actor: str, on_step: Callable[[], None] | None) -> JsonDict:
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
            self._emit(asm)
            holder["card"] = asm.card()
            if backend.halted is not None:  # the write guard stopped the run: hand over to a person
                res["stopped"] = backend.halted
                res["steps"] = max(0, int(res["steps"]) - 1)  # the refused step did not run
                res["rolled_back"] = max(0, int(res["rolled_back"]) - 1)
                res["needs_person"] = True
                holder["card"]["needs_person"] = True
                return "done", res
            return ("cancelled" if res.get("stopped") == "cancelled" else "done"), res

        job = self._launch(actor, wait_s, body, max_steps=max_steps)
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
        return {"kind": "step", "step_id": res.get("last_step_id"), "answer": "auto", "result": result,
                "job": job.id, "moved": 0, "auto": res, "card": card, "plan_hash": card.get("plan_hash")}  # fmt: skip  # noqa: E501

    def _card(self, actor: str) -> JsonDict:
        """The current card. Preparing a step can take seconds (a stage or floor solve), so it runs as a job:
        a card that is ready within ``CARD_WAIT_S`` is returned, else ``status: preparing`` with the job (the
        result is cached, so asking again after the job is done is quick; ``get_job wait_s`` waits)."""
        if self._running():
            return self._preparing()
        holder: JsonDict = {}

        def body(job: Any) -> tuple[str, JsonDict]:
            card = self._engine(actor).card()
            holder["card"] = card
            return "done", {"step_id": card.get("step_id"), "status": card.get("status")}

        job = self._launch(actor, CARD_WAIT_S, body, prepare=True)
        if job.status in ("queued", "running"):
            return self._preparing()
        if job.status == "failed":
            err = job.error or {"code": "internal", "message": "failed"}
            raise ServiceError(err["code"], err["message"])
        out: JsonDict = holder["card"]
        out.setdefault("job", None)
        return out

    def _preparing(self) -> JsonDict:
        return {
            "kind": "card", "plan_hash": None, "state_hash": None, "step_id": None, "status": "preparing",
            "job": self._job.id if self._job is not None else None, "answers": [], "default": "",
            "needs_person": False, "time_capped": False, "attempt": 0, "note": "",
        }  # fmt: skip

    def propose(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        self._wait_prepare()
        try:
            if self._running():
                raise self._busy()
            with self.lock:
                asm = self._engine(actor)
                out = asm.propose(
                    start=args.get("start"), replace=bool(args.get("replace", False)),
                    ops=list(args.get("ops", [])), expected=args.get("expected_plan_hash"),
                    dry_run=bool(args.get("dry_run", False)),
                )  # fmt: skip
                if out["written"]:
                    self._emit(asm)
                return out
        except AssemblyError as exc:
            raise to_service_error(exc) from exc

    def set_review(self, state: str, by: str, actor: str) -> JsonDict:
        try:
            with self.lock:
                asm = self._engine(actor)
                out = asm.set_review(state, by, actor.startswith("human:"))
                self._emit(asm)
                return out
        except AssemblyError as exc:
            raise to_service_error(exc) from exc

    def shapes(self, focus: str | None, actor: str) -> JsonDict:
        try:
            with self.lock:
                return self._engine(actor).shapes(focus)
        except AssemblyError as exc:
            raise to_service_error(exc) from exc


def plan_hash_of(doc: Mapping[str, Any]) -> str:
    return model.plan_hash(doc)
