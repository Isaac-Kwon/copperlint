"""Every registered rule on every committed board: the perturbations it declares must leave its findings
unchanged (see ``perturb.py`` for the declaration)."""

from __future__ import annotations

import pytest
from golden_slices import committed_boards
from perturb import check_invariants, invariants_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

BOARDS = committed_boards()
RULE_IDS = list(REGISTRY.ids())


@pytest.fixture(scope="module")
def models() -> dict[str, tuple[object, ...]]:
    return {}


@pytest.mark.parametrize("rule_id", RULE_IDS)
@pytest.mark.parametrize("board", sorted(BOARDS))
def test_declared_invariants_hold(board: str, rule_id: str, models: dict[str, tuple[object, ...]]) -> None:
    if board not in models:
        r = load_board(BOARDS[board])
        models[board] = (r.static, r.placement, r.routing)
    rule = REGISTRY.get(rule_id)
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    problems = check_invariants(models[board], ruleset, rule)  # type: ignore[arg-type]
    assert not problems, f"{rule_id} on {board} (declares {sorted(invariants_of(rule))}): {problems[:5]}"
