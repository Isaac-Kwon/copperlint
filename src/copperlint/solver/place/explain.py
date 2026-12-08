"""Explainability: stage counters, the move log, budgets and the per-part summary of a run."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from copperlint.core.model import BoardStatic
from copperlint.core.units import nm_to_mm, round_cost
from copperlint.rules.base import Move
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.evaluator import Eval
from copperlint.solver.place.objective import Jump, Objective


@dataclass(slots=True)
class StageRecord:
    name: str
    status: str = "ran"  # ran | skipped | rejected
    candidates: int = 0
    accepted: int = 0
    refresh_jumps: int = 0
    key_before: tuple[int, int, float] = (0, 0, 0.0)
    key_after: tuple[int, int, float] = (0, 0, 0.0)
    stopped: str = (
        "converged"  # converged | budget | time_cap (| cancelled: a cancelled run is never reported)
    )
    wall_s: float = 0.0
    """Wall time of the stage when the run has a clock; not part of the deterministic result body."""
    t0: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "candidates": self.candidates,
            "accepted": self.accepted,
            "refresh_jumps": self.refresh_jumps,
            "key_before": [self.key_before[0], self.key_before[1], round_cost(self.key_before[2])],
            "key_after": [self.key_after[0], self.key_after[1], round_cost(self.key_after[2])],
            "stopped": self.stopped,
        }


def _pose_json(static: BoardStatic, pose: tuple[int, int, int, int]) -> dict[str, Any]:
    ox, oy = static.origin
    return {
        "x_mm": nm_to_mm(pose[0] + ox),
        "y_mm": nm_to_mm(pose[1] + oy),
        "rot_deg": pose[2] / 1000,
        "side": "bottom" if pose[3] else "top",
    }


PLACE_STAGES: tuple[str, ...] = ("anchor_snap", "initial", "legalise", "anneal", "polish")
"""Stage names in run order; ``Recorder.progress`` numbers them from 1."""


@dataclass(slots=True)
class Recorder:
    """Counts candidates against the global budget, applies accepted moves and writes the move log."""

    static: BoardStatic
    config: PlaceConfig
    clock: Callable[[], float] | None = None
    started: float = 0.0
    records: list[StageRecord] = field(default_factory=lambda: [])
    lines: list[dict[str, Any]] = field(default_factory=lambda: [])
    part_gain: dict[int, float] = field(default_factory=lambda: {})
    total_candidates: int = 0
    seq: int = 0
    current: StageRecord | None = None
    time_capped: bool = False
    stage_limit: int | None = None
    """Candidates the current stage may spend (None: only the global budget limits it)."""
    cancel: Callable[[], bool] | None = None
    """Polled at every budget check; True stops the run like an exhausted budget (the caller discards it)."""
    cancelled: bool = False

    def progress(self) -> dict[str, Any]:
        """Where the run is: the current (or last) stage, 1-based, and the candidates spent so far."""
        name = (
            self.current.name if self.current is not None else (self.records[-1].name if self.records else "")
        )
        idx = PLACE_STAGES.index(name) + 1 if name in PLACE_STAGES else 0
        return {
            "stage": name or "preparing",
            "stage_index": idx,
            "stages": len(PLACE_STAGES),
            "candidates_used": self.total_candidates,
            "candidates_max": self.config.max_candidates,
        }

    def attach(self, obj: Objective) -> None:
        """Log every refresh jump of the objective, whoever triggers it."""
        obj.on_jump = self._on_jump

    def _on_jump(self, j: Jump) -> None:
        self.jump(self.current.name if self.current is not None else "", j)

    def begin(self, name: str, obj: Objective, limit: int | None = None) -> StageRecord:
        self.stage_limit = limit
        rec = StageRecord(name, key_before=obj.key())
        if self.clock is not None:
            rec.t0 = self.clock()
        self.records.append(rec)
        self.current = rec
        return rec

    def end(self, obj: Objective, stopped: str = "converged") -> None:
        rec = self.current
        assert rec is not None
        rec.key_after = obj.key()
        rec.stopped = stopped
        self.stage_limit = None
        if self.clock is not None:
            rec.wall_s = self.clock() - rec.t0
        self.current = None

    def skipped(self, name: str, obj: Objective, status: str = "skipped") -> None:
        k = obj.key()
        self.records.append(StageRecord(name, status, key_before=k, key_after=k))

    def halted(self) -> bool:
        """The run was cancelled or its time cap is over (flags set); counts nothing. Long searches that
        spend no candidates for a while poll this so the cap holds."""
        if self.cancelled or (self.cancel is not None and self.cancel()):
            self.cancelled = True
            return True
        if (
            self.config.time_cap_s is not None
            and self.clock is not None
            and self.clock() - self.started >= self.config.time_cap_s
        ):
            self.time_capped = True
        return self.time_capped

    def spend(self, k: int = 1) -> bool:
        """Count ``k`` candidate evaluations; False when the global budget or the time cap is reached."""
        if self.cancelled or (self.cancel is not None and self.cancel()):
            self.cancelled = True
            return False
        if self.total_candidates >= self.config.max_candidates:
            return False
        if (
            self.stage_limit is not None
            and self.current is not None
            and self.current.candidates >= self.stage_limit
        ):
            return False
        if (
            self.config.time_cap_s is not None
            and self.clock is not None
            and self.clock() - self.started >= self.config.time_cap_s
        ):
            self.time_capped = True
            return False
        self.total_candidates += k
        if self.current is not None:
            self.current.candidates += k
        return True

    @property
    def exhausted(self) -> bool:
        return self.total_candidates >= self.config.max_candidates or self.time_capped or self.cancelled

    def stop_reason(self) -> str:
        return "cancelled" if self.cancelled else "time_cap" if self.time_capped else "budget"

    def commit(self, obj: Objective, kind: str, move: Move, ev: Eval) -> list[Jump]:
        """Apply an accepted move to the objective and log it."""
        before = [obj.pose(r) for r in move.rows]
        jumps = obj.apply(move, ev)
        rec = self.current
        stage = rec.name if rec is not None else ""
        if rec is not None:
            rec.accepted += 1
        gain = ev.dsoft + self.config.shaping_scale * ev.dshape
        share = gain / len(move.rows)
        for r in move.rows:
            self.part_gain[r] = self.part_gain.get(r, 0.0) + share
        self.seq += 1
        if self.config.log_level == "accepted":
            fps = self.static.footprints
            self.lines.append(
                {
                    "seq": self.seq,
                    "stage": stage,
                    "kind": kind,
                    "ids": [fps[r].key for r in move.rows],
                    "refs": [fps[r].ref for r in move.rows],
                    "from": [_pose_json(self.static, p) for p in before],
                    "to": [
                        _pose_json(self.static, (x, y, rot, sd))
                        for x, y, rot, sd in zip(move.x, move.y, move.rot, move.side, strict=True)
                    ],
                    "dc": ev.dc,
                    "dm_nm": ev.dm,
                    "dsoft": round_cost(ev.dsoft),
                    "dshape": round_cost(ev.dshape),
                    "rules": {r: [c, m, round_cost(s)] for r, c, m, s in ev.by_rule},
                }
            )
        return jumps

    def jump(self, stage: str, j: Jump) -> None:
        if self.current is not None:
            self.current.refresh_jumps += 1
        self.seq += 1
        if self.config.log_level == "accepted":
            self.lines.append(
                {
                    "seq": self.seq,
                    "stage": stage,
                    "kind": "refresh",
                    "rule": j.rule,
                    "dsoft": round_cost(j.delta),
                }
            )

    def top_parts(self, limit: int = 10) -> list[tuple[int, float]]:
        items = sorted(self.part_gain.items(), key=lambda kv: (kv[1], kv[0]))
        return [(r, g) for r, g in items if g < 0][:limit]

    def move_log_bytes(self) -> bytes:
        import json

        return b"".join(
            json.dumps(line, sort_keys=True, separators=(",", ":")).encode() + b"\n" for line in self.lines
        )
