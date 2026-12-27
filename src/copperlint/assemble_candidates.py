"""Several assemblies of one board, each routed, and the one that routes best (``assemble --candidates``).

Candidate 0 is the assembly as it runs without this module. Every further one assembles the same plan again
with a floorplan's target per top cluster (``solver.assemble.floorplan``, one seed each, made from candidate
0's result). Each placed copy is then routed into ``<out>/candidates/<n>/`` and the candidates are ordered by
what the router and the lint report: runs that finished first, then the HARD count, the open connections and
the SOFT cost of the routed copy, then the number. Candidate 0 is one of them, so the choice never routes worse than
it under the same routing options.

The candidates run in worker processes; which one is chosen does not depend on how many. Each folder holds the
placed board, its plan, the project files the router reads, and the routed copy with its route result.
"""

from __future__ import annotations

import multiprocessing
import os
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import numpy as np

from copperlint.assembling import (
    Assembler,
    StrategyHooks,
    _pinned_rows,  # pyright: ignore[reportPrivateUsage]
    _tie_nets,  # pyright: ignore[reportPrivateUsage]
)
from copperlint.core.model import Placement
from copperlint.pipeline import PipelineError
from copperlint.rules.builtin._intent import approved, resolve_token
from copperlint.solver.assemble.floorplan import targets

MAX: Final = 8
"""Most candidates of one call."""
MAX_WORKERS: Final = 4
FOLDER: Final = "candidates"
PROJECT_SUFFIXES: Final = (".kicad_pro", ".kicad_dru")
"""Project files the router reads beside a board (net classes, via rules)."""

Target = tuple[int, int, int]
Poses = tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]


@dataclass(frozen=True, slots=True)
class Job:
    """What a worker needs to assemble one candidate; plain data."""

    board: Path
    intent: Path | None
    fab: str | None
    plan: dict[str, Any]
    """The plan every candidate starts from, without progress."""
    target: dict[str, Target]
    folder: Path
    max_steps: int
    time_cap: float | None


@dataclass(slots=True)
class Candidate:
    index: int
    poses: Poses
    plan: dict[str, Any]
    run: dict[str, Any]
    """The result of ``Assembler.auto``."""
    wall_s: float
    same_as: int | None = None
    """An earlier candidate with the same poses: this one is not routed."""
    route: dict[str, Any] | None = None
    """``connections``, ``open``, ``hard``, ``soft`` of the routed copy; None: not routed."""
    error: str | None = None

    def key(self) -> tuple[Any, ...]:
        r = self.route
        numbers = (1, 0, 0, 0.0) if r is None else (0, r["hard"], r["open"], r["soft"])
        return (self.run["stopped"] != "done", *numbers, self.index)


@dataclass(slots=True)
class Choice:
    chosen: Candidate
    rows: list[Candidate] = field(default_factory=lambda: list[Candidate]())
    wall_s: float = 0.0


def poses_of(pl: Placement) -> Poses:
    return (
        tuple(int(v) for v in pl.x),
        tuple(int(v) for v in pl.y),
        tuple(int(v) for v in pl.rot),
    )


def with_poses(pl: Placement, poses: Poses) -> Placement:
    x, y, rot = (np.array(v, dtype=np.int64) for v in poses)
    return Placement(x, y, rot, np.asarray(pl.side), pl.locked, pl.outline)


def make_targets(asm: Assembler, count: int) -> list[dict[str, Target]]:
    """``count`` floorplans of the board as ``asm``'s finished run left it (seeds 0, 1, ...). Its blocks are
    the top clusters at the end: a block the run dissolved is dissolved again before its children go down."""
    ctx = asm._load(repair=False)  # pyright: ignore[reportPrivateUsage]
    if ctx is None:
        return []
    snap, plan = ctx.snap, ctx.plan
    signal, rail = _tie_nets(snap)
    groups: list[list[int]] = []
    for e in approved(snap.intent, "groups"):
        rows = [resolve_token(snap.static, snap.intent, str(t)) for t in e.get("components") or ()]
        groups.append([r for r in rows if r is not None])
    return [
        targets(
            snap.static,
            snap.placement,
            plan,
            pinned=_pinned_rows(snap),
            nets=signal | rail,
            groups=groups,
            seed=seed,
        )
        for seed in range(count)
    ]


def write_copy(folder: Path, board: Path, text: str) -> Path:
    """The placed copy and the board's project files in a candidate's folder."""
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / board.name
    out.write_bytes(text.encode("utf-8"))
    for suffix in PROJECT_SUFFIXES:
        src, dst = board.with_suffix(suffix), out.with_suffix(suffix)
        if src.is_file():
            dst.write_bytes(src.read_bytes())
        elif dst.exists():
            dst.unlink()  # an earlier run's copy of a project file the board no longer has
    return out


def _assemble(job: Job) -> tuple[Poses, dict[str, Any], dict[str, Any], float]:
    from copperlint.assemble_cli import PLAN_DIR, PLAN_NAME, OfflineBackend
    from copperlint.io.kicad_file.writer import patch_board

    t0 = time.monotonic()
    be = OfflineBackend(job.board, job.folder / PLAN_DIR / PLAN_NAME, job.intent, job.fab)
    be.write_plan(job.plan)
    asm = Assembler(be, hooks=StrategyHooks(target=lambda c: job.target.get(c.id)))
    cap = job.time_cap
    res = asm.auto(
        job.max_steps, cancelled=(lambda: time.monotonic() - t0 > cap) if cap is not None else None
    )
    write_copy(job.folder, job.board, patch_board(be.raw, be.static, be.start, be.placement))
    return poses_of(be.placement), be.plan or {}, res, time.monotonic() - t0


def _route(copy: Path, intent: Path | None, fab: str | None, lns: bool) -> dict[str, Any]:
    from copperlint.routing import route_file
    from copperlint.solver.route import RouteOptions

    out = route_file(
        copy,
        copy.with_name(f"{copy.stem}.routed.kicad_pcb"),
        options=RouteOptions(lns=lns),
        fab=fab,
        intent=intent,
        lint_after=True,
        overwrite_copy=True,
    )
    return route_numbers(out.result["body"])


def route_numbers(body: Mapping[str, Any]) -> dict[str, Any]:
    """The numbers a routed candidate is judged by. ``open`` counts connections, as KiCad's unconnected items
    do; the lint's ROUTE-OPEN count would count nets, and leaves out nets whose zone is not filled."""
    after, counts = body["lint_after"], body["counts"]
    return {
        "connections": int(counts["connections"]),
        "open": int(counts["unrouted"]),
        "hard": int(after["hard"]),
        "soft": float(after["soft_cost"]),
    }


def worker_count(jobs: int) -> int:
    return max(1, min(MAX_WORKERS, (os.cpu_count() or 2) // 2, jobs))


def choose(
    first: Candidate,
    first_copy: Path,
    jobs: Sequence[Job],
    *,
    intent: Path | None,
    fab: str | None,
    lns: bool,
) -> Choice:
    """Assemble ``jobs`` (candidates 1, 2, ...), route every distinct placement and order them all."""
    t0 = time.monotonic()
    rows = [first]
    ctx = multiprocessing.get_context("spawn")
    try:
        with ProcessPoolExecutor(worker_count(len(jobs) + 1), mp_context=ctx) as pool:
            routes: dict[int, Future[dict[str, Any]]] = {0: pool.submit(_route, first_copy, intent, fab, lns)}
            made = [pool.submit(_assemble, j) for j in jobs]
            seen = {first.poses: 0}
            for i, (job, fut) in enumerate(zip(jobs, made, strict=True), start=1):
                poses, plan, res, wall = fut.result()
                c = Candidate(i, poses, plan, res, wall, same_as=seen.get(poses))
                rows.append(c)
                if c.same_as is None:
                    seen[poses] = i
                    routes[i] = pool.submit(_route, job.folder / job.board.name, intent, fab, lns)
            for i, fut in sorted(routes.items()):
                try:
                    rows[i].route = fut.result()
                except (PipelineError, ValueError, OSError) as exc:
                    rows[i].error = str(exc)
    except BrokenProcessPool as exc:
        raise PipelineError("a candidate's worker process stopped (out of memory?)") from exc
    ranked = [c for c in rows if c.same_as is None]
    return Choice(min(ranked, key=Candidate.key), rows, time.monotonic() - t0)


def report_rows(choice: Choice) -> dict[str, Any]:
    """The ``candidates`` object of the assembly report."""

    def row(c: Candidate) -> Mapping[str, Any]:
        out: dict[str, Any] = {
            "index": c.index,
            "from": "assembly" if c.index == 0 else "floorplan",
            "stopped": c.run["stopped"],
            "route": c.route,
            "assemble_s": round(c.wall_s, 3),
        }
        if c.same_as is not None:
            out["same_as"] = c.same_as
        if c.error is not None:
            out["error"] = c.error
        return out

    return {"chosen": choice.chosen.index, "rows": [row(c) for c in choice.rows]}
