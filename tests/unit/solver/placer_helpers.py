"""Shared helpers for the placer tests. Also lets them import the toy rules of the rule-engine tests."""

from __future__ import annotations

import random
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

from copperlint.core.model import BoardStatic, Placement, Routing, canonical_json
from copperlint.pipeline import NO_FAB, default_ruleset
from copperlint.rules.engine import lint
from copperlint.solver.place import PlaceConfig, PlaceResult, place

FAB = NO_FAB
RULESET = default_ruleset()


def run(
    static: BoardStatic,
    pl: Placement,
    rt: Routing,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any] | None = None,
    **cfg: Any,
) -> PlaceResult:
    cfg.setdefault("polish_max_passes", 3)
    cfg.setdefault("max_candidates", 6000)
    return place(static, pl, rt, intent or {}, FAB, RULESET, facts, PlaceConfig(**cfg))


def full_lint(
    static: BoardStatic,
    pl: Placement,
    rt: Routing,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return lint(static, pl, rt, intent or {}, FAB, RULESET, facts=facts)["body"]


def with_locks(pl: Placement, rows: set[int]) -> Placement:
    locked = np.array([i in rows for i in range(pl.n)], dtype=np.bool_)
    return Placement(x=pl.x, y=pl.y, rot=pl.rot, side=pl.side, locked=locked, outline=pl.outline)


def random_rows(n: int, seed: int, k: int) -> set[int]:
    return set(random.Random(seed).sample(range(n), k))


def poses(pl: Placement) -> list[tuple[int, int, int, int]]:
    return list(zip(pl.x.tolist(), pl.y.tolist(), pl.rot.tolist(), pl.side.tolist(), strict=True))


def same_bytes(a: Placement, b: Placement) -> bool:
    return canonical_json(a) == canonical_json(b)


def approved(**entry: Any) -> dict[str, Any]:
    return {"provenance": {"by": "human"}, "status": "approved", **entry}


_RULES_TESTS = str(Path(__file__).resolve().parents[1] / "rules")
if _RULES_TESTS not in sys.path:
    sys.path.append(_RULES_TESTS)
