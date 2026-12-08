"""ORIENT names where its minimum share came from (board-wide only: no instance keys)."""

from __future__ import annotations

from limits_support import source
from soft_board_builder import run
from test_orient import RULE, row


def test_the_share_changes_the_verdict_and_is_reported() -> None:
    static, pl, facts = row(5, [0, 0, 0, 90_000, 90_000])
    assert run(RULE, static, pl, facts=facts)[0] == []
    vs, _ = run(RULE, static, pl, facts=facts, params={"min_share": 0.6})
    assert len(vs) == 2
    for v in vs:
        src = source(v)
        assert src["param"] == "min_share" and src["layer"] in {"board", "ruleset"}


def test_the_default_share_is_reported_as_the_default() -> None:
    static, pl, facts = row(4, [0, 0, 180_000, 0])
    (v,), _ = run(RULE, static, pl, facts=facts)
    assert source(v)["layer"] == "default"
