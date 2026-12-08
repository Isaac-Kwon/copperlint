"""Background jobs (DRC runs, human checkpoint requests): ids ``job-1``, ``job-2``, ... per daemon run."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from copperlint.daemon.errors import ServiceError

JOB_STATUSES = ("queued", "running", "done", "failed", "cancelled")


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

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._next = 1

    def new(self, kind: str, session: str, **meta: Any) -> Job:
        with self._lock:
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
