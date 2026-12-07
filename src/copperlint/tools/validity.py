"""Lint validity on human boards: per-rule firing statistics and deterministic violation samples.

Public boards made by engineers are assumed mostly good, so a rule that fires on many of them is suspect.
This module holds the pure part (aggregation and sampling over plain report violations); the board
loop and the rendering are in ``scripts/validity.py``.

A violation dict is the report's ``body.violations`` entry. Aggregate entries (no footprint ids: the
``below_limit`` residual of the distance rules, the HPWL total) are counted separately and never sampled,
because they are not instances a person can judge.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

M1_RULES: Final[tuple[str, ...]] = (
    "HARD-OVERLAP",
    "HARD-OUTLINE",
    "HARD-ANCHOR",
    "HARD-KEEPOUT",
    "PROX-DECAP",
    "PROX-CRIT",
    "EDGE-COURTYARD",
    "DFA-SPACE",
    "HPWL",
    "CROSS",
    "SIDE",
)
SAMPLE_SIZE: Final = 8

Violation = Mapping[str, Any]


def is_aggregate(v: Violation) -> bool:
    """True for entries that stand for many instances (no footprint ids)."""
    return not v.get("ids")


@dataclass(frozen=True)
class RuleStats:
    """What one rule did over the board set (instances = non-aggregate violations)."""

    rule: str
    boards_total: int
    boards_fired: int
    instances: int
    aggregates: int
    per_board: Mapping[str, int] = field(default_factory=lambda: {})


def aggregate(
    per_board: Mapping[str, Sequence[Violation]], rules: Iterable[str] = M1_RULES
) -> dict[str, RuleStats]:
    """Per-rule counts. ``per_board`` maps a board name to its report violations (boards that failed to
    lint are left out by the caller and counted nowhere)."""
    out: dict[str, RuleStats] = {}
    for rule in rules:
        counts: dict[str, int] = {}
        aggs = 0
        for board in sorted(per_board):
            inst = 0
            for v in per_board[board]:
                if v.get("rule") != rule:
                    continue
                if is_aggregate(v):
                    aggs += 1
                else:
                    inst += 1
            if inst:
                counts[board] = inst
        out[rule] = RuleStats(
            rule=rule,
            boards_total=len(per_board),
            boards_fired=len(counts),
            instances=sum(counts.values()),
            aggregates=aggs,
            per_board=counts,
        )
    return out


def _rank(seed: str, board: str, vid: str) -> str:
    return hashlib.sha256(f"{seed}|{board}|{vid}".encode()).hexdigest()


def sample(
    per_board: Mapping[str, Sequence[Violation]], rule: str, k: int = SAMPLE_SIZE, seed: str = "validity"
) -> list[tuple[str, Violation]]:
    """Up to ``k`` (board, violation) pairs of ``rule``, deterministic and spread over boards.

    Within a board the violations are ordered by a hash of (seed, board, id); boards are visited
    round-robin in name order, so one noisy board cannot fill the sample.
    """
    queues: dict[str, list[Violation]] = {}
    for board in sorted(per_board):
        items = [v for v in per_board[board] if v.get("rule") == rule and not is_aggregate(v)]
        if items:
            queues[board] = sorted(items, key=lambda v, b=board: _rank(seed, b, str(v.get("id"))))
    picked: list[tuple[str, Violation]] = []
    depth = 0
    while len(picked) < k and queues:
        progressed = False
        for board in sorted(queues):
            q = queues[board]
            if depth < len(q) and len(picked) < k:
                picked.append((board, q[depth]))
                progressed = True
        if not progressed:
            break
        depth += 1
    return picked


def fp_rate(tp: int, fp: int, inp: int) -> tuple[float | None, float | None]:
    """False-positive share of judged samples: ``fp / (tp + fp)`` and ``(fp + inp) / n``.

    The first treats input problems as outside the rule's logic, the second as part of the lint's
    failure. None when nothing was judged.
    """
    n = tp + fp + inp
    if n == 0:
        return None, None
    rule_only = fp / (tp + fp) if tp + fp else None
    return rule_only, (fp + inp) / n


def holdout_line(per_board: Mapping[str, Sequence[Violation]], rules: Iterable[str] = M1_RULES) -> str:
    """One aggregate line for the hold-out boards: counts only, no board names, no per-board detail."""
    boards = len(per_board)
    totals = defaultdict(int)
    for vs in per_board.values():
        for v in vs:
            if v.get("rule") in set(rules) and not is_aggregate(v):
                totals[str(v["rule"])] += 1
    parts = ", ".join(f"{r} {totals[r]}" for r in rules)
    return f"hold-out ({boards} boards, instances pooled): {parts}"
