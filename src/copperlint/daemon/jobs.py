"""Background jobs (DRC runs, human checkpoint requests): ids ``job-1``, ``job-2``, ... per daemon run."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final

from copperlint.daemon.errors import ServiceError

JOB_STATUSES = ("queued", "running", "done", "failed", "cancelled")
KEEP_FINISHED: Final = 200
"""Finished jobs kept for ``get_job`` (heuristic); a running or queued job is never dropped."""
KEEP_FINISHED_S: Final = 3600.0
"""A finished job older than this is dropped (heuristic)."""


@dataclass
class Job:
    id: str
    kind: str  # "drc" or "checkpoint"
    session: str
    status: str = "queued"
    result: dict[str, Any] | None = None
    error: dict[str, str] | None = None
    meta: dict[str, Any] = field(default_factory=lambda: {})
    cancel: threading.Event = field(default_factory=threading.Event)
    """Set by a cancel request; a placer job polls it at every budget check."""
    progress: Callable[[], dict[str, Any]] | dict[str, Any] | None = None
    """Where the job is: a callable read while it runs (placer), or the last dict it stored (assembly)."""
    ended: float | None = None
    """``time.monotonic()`` when the job reached a final status."""

    def view(self) -> dict[str, Any]:
        out: dict[str, Any] = {"job": self.id, "kind": self.kind, "status": self.status}
        if callable(self.progress):
            if self.status == "running":
                out["progress"] = self.progress()
        elif self.progress is not None:
            out["progress"] = self.progress
        if self.meta.get("launch") is not None:
            out["launch"] = self.meta["launch"]
        if self.result is not None:
            out["result"] = self.result
        if self.error is not None:
            out["error"] = self.error
        return out


class JobRegistry:
    """Thread-safe job table with sequential ids. One per daemon; board sessions share it."""

    def __init__(
        self,
        keep: int = KEEP_FINISHED,
        keep_s: float = KEEP_FINISHED_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._next = 1
        self._keep = keep
        self._keep_s = keep_s
        self._clock = clock

    def _prune(self) -> None:
        """Drop finished jobs past the age limit, then the oldest past the count limit (lock held)."""
        now = self._clock()
        done = [j for j in self._jobs.values() if j.status not in ("queued", "running")]
        old = {j.id for j in done if j.ended is not None and now - j.ended > self._keep_s}
        rest = [j for j in done if j.id not in old]
        old |= {j.id for j in rest[: max(0, len(rest) - self._keep)]}  # dict order is creation order
        for jid in old:
            del self._jobs[jid]

    def new(self, kind: str, session: str, **meta: Any) -> Job:
        with self._lock:
            self._prune()
            job = Job(f"job-{self._next}", kind, session, meta=dict(meta))
            self._next += 1
            self._jobs[job.id] = job
            return job

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ServiceError("not_found", f"no job {job_id}", http_status=404)
        return job

    def update(
        self,
        job: Job,
        status: str,
        *,
        result: dict[str, Any] | None = None,
        error: dict[str, str] | None = None,
    ) -> None:
        with self._lock:
            job.status = status
            if status not in ("queued", "running") and job.ended is None:
                job.ended = self._clock()
            if result is not None:
                job.result = result
            if error is not None:
                job.error = error

    def running(self, session: str | None = None) -> list[Job]:
        with self._lock:
            return [
                j
                for j in self._jobs.values()
                if j.status in ("queued", "running") and (session is None or j.session == session)
            ]
