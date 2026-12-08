"""An in-memory ``Backend`` for the staged assembly runner: the board is held as poses, a commit is one HARD
gated replacement (rolled back when the HARD count rises, as a session step is), the plan lives in memory.
Used by the bench arm; nothing is written to the board file."""

from __future__ import annotations

import copy
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from copperlint.assembling import AssemblyError, Commit, Pose, Snapshot
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.pipeline import (
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _load_text_and_board,  # pyright: ignore[reportPrivateUsage]
    default_ruleset,
    load_fab,
    load_intent,
)
from copperlint.rules.engine import lint
from copperlint.rules.registry import RuleSet


@dataclass
class MemoryBackend:
    raw: str
    static: BoardStatic
    start: Placement
    routing: Routing
    intent: dict[str, Any]
    fab: Mapping[str, Any]
    ruleset: RuleSet
    facts: Mapping[str, Any]
    board_file: str
    actor: str = "bench"
    placement: Placement = field(init=False)
    commits: int = 0
    _plan: dict[str, Any] | None = None
    _snap: Snapshot | None = None

    def __post_init__(self) -> None:
        self.placement = self.start

    @classmethod
    def load(
        cls, board: Path, fab: str | Path | None = None, intent: Mapping[str, Any] | None = None
    ) -> MemoryBackend:
        """The board file with the default intent (plus the sections of ``intent``, for tests)."""
        raw = board.read_bytes().decode("utf-8")
        _, read = _load_text_and_board(board)
        intent = {**load_intent(None), **(intent or {})}
        facts = _board_provider(raw, read, None)(read.static, read.placement, read.routing, intent)
        return cls(raw, read.static, read.placement, read.routing, intent, load_fab(fab), default_ruleset(),
                   facts, board.name)  # fmt: skip

    def _hash(self, pl: Placement) -> str:
        h = hashlib.sha256()
        for a in (pl.x, pl.y, pl.rot):
            h.update(np.ascontiguousarray(a, dtype=np.int64).tobytes())
        return h.hexdigest()[:16]

    def report(self, pl: Placement | None = None) -> dict[str, Any]:
        at = pl if pl is not None else self.placement
        return lint(self.static, at, self.routing, self.intent, self.fab, self.ruleset, facts=self.facts)

    def snapshot(self) -> Snapshot:
        if self._snap is None:
            hard = int(self.report()["body"]["summary"]["hard"])
            self._snap = Snapshot(
                self.static, self.placement, self.routing, self.intent, self.fab, self.ruleset, self.facts,
                frozenset(), frozenset(), self._hash(self.placement), hard, self.board_file,
            )  # fmt: skip
        return self._snap

    def read_plan(self) -> dict[str, Any] | None:
        return copy.deepcopy(self._plan)

    def write_plan(self, doc: dict[str, Any]) -> None:
        self._plan = copy.deepcopy(doc)

    def plan_path(self) -> str:
        return "memory:assembly.yaml"

    def commit(
        self, poses: Mapping[int, Pose], label: str, release: Sequence[int], expected_state: str
    ) -> Commit:  # noqa: ARG002, E501
        snap = self.snapshot()
        if expected_state != snap.state_hash:
            raise AssemblyError("stale_state", "the board changed", retryable=True)
        pl = self.placement
        x, y, rot = pl.x.copy(), pl.y.copy(), pl.rot.copy()
        for r, p in poses.items():
            x[r], y[r], rot[r] = p
        new = Placement(x, y, rot, pl.side, pl.locked, pl.outline)
        after = int(self.report(new)["body"]["summary"]["hard"])
        if after > snap.hard:
            return Commit(False, snap.hard, after, 0)
        self.placement = new
        self._snap = None
        self.commits += 1
        return Commit(True, snap.hard, after, len(poses))

    def now(self) -> str | None:
        return None
