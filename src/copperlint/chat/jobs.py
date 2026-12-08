"""Placer and DRC jobs inside a chat: the harness waits for a job, the model does not poll.

A model that starts a job and then calls ``get_job`` over and over spends one model request per poll (a 30
request budget was gone in 28 polls). Here the chat's tool call waits itself, in slices of ``get_job
wait_s``, shows progress to the person, and hands the model only the final result. Waiting makes no model
request and counts only as wall time of its own (``Budgets.job_wall_s``), not of the message's
``wall_s``.

Pure Python: the tool calls go through a caller the manager passes in (the MCP handlers, or a fake in tests).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

JsonDict = dict[str, Any]

WAIT_SLICE_S = 5
"""``get_job`` ``wait_s`` per slice; also the longest a Stop waits to be noticed (heuristic)."""
JOB_RESULT_CHARS = 2000
"""The final job view in a tool result; a longer one is cut and marked ``truncated`` (heuristic)."""
PLACE_WAIT_EXTRA_S = 60
"""A placer job is waited for ``time_cap_s`` plus this (heuristic)."""
JOB_WAIT_MAX_S: dict[str, float] = {"drc": 600.0, "assembly": 600.0}
"""Longest wait per job kind other than ``place`` (heuristic); checkpoint jobs are never waited for."""
JOB_TOOLS = ("run_placer", "run_drc", "assembly_step")
JOB_KIND = {"run_placer": "place", "run_drc": "drc", "assembly_step": "assembly"}
RUNNING = ("queued", "running")
CANCELLABLE = ("place", "assembly")


def is_final(view: Mapping[str, Any]) -> bool:
    return view.get("status") not in RUNNING


def launched_job(tool: str, out: Mapping[str, Any]) -> str | None:
    """The job id when a call of ``tool`` started a job that is not final yet."""
    job = out.get("job")
    if tool not in JOB_TOOLS or not isinstance(job, str) or not job:
        return None
    if tool == "assembly_step" and out.get("result") != "running":
        return None
    return job


def cut_view(view: Mapping[str, Any], limit: int = JOB_RESULT_CHARS) -> JsonDict:
    """The job view, its ``result`` cut when the whole is longer than ``limit`` characters."""
    out: JsonDict = dict(view)
    text = json.dumps(out, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= limit:
        return out
    result = json.dumps(out.pop("result", None), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    room = max(200, limit - len(json.dumps(out, ensure_ascii=False)) - 40)
    out["result"] = result[:room]
    out["truncated"] = True
    return out


def progress_text(job: str, kind: str, view: Mapping[str, Any]) -> str:
    """One line for the person: ``job-3 (place): running, legalise 3/5, 42 s``."""
    status = str(view.get("status") or "running")
    parts = [status]
    pr = view.get("progress")
    if isinstance(pr, dict) and pr.get("stage"):
        parts.append(f"{pr['stage']} {pr.get('stage_index', '?')}/{pr.get('stages', '?')}")  # pyright: ignore[reportUnknownMemberType]
        if isinstance(pr.get("elapsed_s"), (int, float)):  # pyright: ignore[reportUnknownMemberType]
            parts.append(f"{float(pr['elapsed_s']):.0f} s")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    return f"{job} ({kind}): " + ", ".join(parts)


def final_text(job: str, kind: str, view: Mapping[str, Any]) -> str:
    """The closing line of a job: ``job-3 (place): done, stopped at the time cap``."""
    text = progress_text(job, kind, view)
    res = view.get("result")
    if view.get("status") == "done" and isinstance(res, dict) and res.get("time_capped"):  # pyright: ignore[reportUnknownMemberType]
        text += ", stopped at the time cap"
    return text


@dataclass
class JobRecord:
    """A job a chat started: what the person sees and what the model may ask about."""

    job: str
    kind: str
    tool: str
    view: JsonDict = field(default_factory=lambda: {})
    item: int | None = None
    """Index of the chat item that shows its progress."""
    cap_s: float | None = None
    stopped: bool = False
    """Cancelled because the person pressed Stop."""
    announced: bool = False
    """The closing notice of the job is in the chat."""

    @property
    def final(self) -> bool:
        return bool(self.view) and is_final(self.view)


Caller = Callable[[str, JsonDict], tuple[JsonDict, bool]]
"""``(tool, args) -> (output, is_error)`` for the chat's own MCP session; ``session`` is filled in."""


class JobWaiter:
    """Waits for one job with ``get_job wait_s`` slices. ``stopped`` says the person pressed Stop;
    ``progress`` is told after every slice; ``budget_left`` is the seconds of waiting this message may still
    spend; ``spent`` books the time of a slice."""

    def __init__(
        self,
        call: Caller,
        clock: Callable[[], float],
        *,
        stopped: Callable[[], bool],
        progress: Callable[[JobRecord], None],
        budget_left: Callable[[], float],
        spent: Callable[[float], None],
    ) -> None:
        self.call = call
        self.clock = clock
        self.stopped = stopped
        self.progress = progress
        self.budget_left = budget_left
        self.spent = spent

    def limit(self, kind: str, cap_s: float | None) -> float:
        if kind == "place":
            base = (cap_s if cap_s is not None else 120.0) + PLACE_WAIT_EXTRA_S
        else:
            base = JOB_WAIT_MAX_S.get(kind, 600.0)
        return max(0.0, min(base, self.budget_left()))

    def wait(self, rec: JobRecord, own: bool = True) -> JsonDict:
        """The job's final view, or its last running view with ``waited_s`` and a ``note`` when the wait
        ended first (time limit, or Stop; on Stop the job is cancelled, unless it is not this chat's:
        ``own`` false)."""
        limit = self.limit(rec.kind, rec.cap_s)
        waited = 0.0
        while True:
            if self.stopped():
                return self._stop(rec, waited, own)
            if waited >= limit:
                view = dict(rec.view)
                view["waited_s"] = round(waited, 1)
                view["note"] = "still running; cancel_job stops it"
                return view
            t0 = self.clock()
            out, err = self.call("get_job", {"job": rec.job, "wait_s": WAIT_SLICE_S})
            dt = max(0.0, self.clock() - t0)
            waited += max(dt, 0.001)  # a fake clock that never advances must still end
            self.spent(dt)
            if err:
                rec.view = {"job": rec.job, "status": "unknown", "error": out}
                self.progress(rec)
                return {**rec.view, "waited_s": round(waited, 1)}
            rec.view = out
            self.progress(rec)
            if is_final(out):
                return out

    def _stop(self, rec: JobRecord, waited: float, own: bool = True) -> JsonDict:
        """Stop pressed: cancel the job (nothing is applied) and report how it ended. A job this chat did
        not start is left running: no call is made."""
        if not own:
            view = dict(rec.view)
            view["waited_s"] = round(waited, 1)
            view["note"] = "stopped waiting; the job is not this chat's and keeps running"
            return view
        rec.stopped = True
        view = cancel(self.call, rec)
        view["waited_s"] = round(waited, 1)
        if is_final(view) and view.get("status") == "cancelled":
            view["note"] = f"stopped by the person; the job was cancelled; {cancelled_effect(rec.kind, view)}"
        else:
            view["note"] = "stopped by the person; the job may still be winding down"
        self.progress(rec)
        return view


def cancelled_effect(kind: str, view: Mapping[str, Any]) -> str:
    """What a cancelled job left behind: a placer job applies nothing, an assembly job keeps its steps."""
    if kind != "assembly":
        return "nothing was applied"
    res = view.get("result")
    n = res.get("steps") if isinstance(res, dict) else None  # pyright: ignore[reportUnknownMemberType]
    if isinstance(n, int) and not isinstance(n, bool):
        return f"{n} steps were already committed and stay on the board"
    return "steps already taken stay on the board"


def cancel(call: Caller, rec: JobRecord) -> JsonDict:
    """``cancel_job`` for a job of the chat (other kinds are left running). Never raises."""
    if rec.kind not in CANCELLABLE:
        return {**rec.view, "note": f"a {rec.kind} job cannot be cancelled"}
    out, err = call("cancel_job", {"job": rec.job})
    if not err and isinstance(out.get("status"), str):
        rec.view = out
    elif err:
        return {**rec.view, "cancel_error": out}
    return dict(rec.view)
