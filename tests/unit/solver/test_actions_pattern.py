"""The ``apply_pattern`` action: one move for the whole entry, frozen parts skipped, approval outside a
preview, no member-by-member legalise."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from hard_boards import MM, Part, build, rect, row

from copperlint.core.model import BoardStatic, Outline, Placement
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.solver import actions
from copperlint.solver.actions import Resolution, resolve_actions
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.patterns import base

MANY = 30
"""More parts than one call may list as actions."""
STATIC, PLACEMENT, ROUTING = build(
    [
        *(Part(f"R{i}", w=MM, h=MM, x=(i - 1) * 3 * MM, y=0) for i in range(1, MANY + 1)),
        Part("R90", w=MM, h=MM, x=0, y=10 * MM, locked=True),
        Part("R91", w=MM, h=MM, x=5 * MM, y=10 * MM),
    ],
    # the whole row is on the board: a part without pads is judged by its courtyard at the outline
    outline=Outline(rect(-50 * MM, -50 * MM, 100 * MM, 50 * MM)),
    origin=(100 * MM, 50 * MM),
)
REFS = [f"R{i}" for i in range(1, MANY + 1)] + ["R90", "R91"]
ENTRY: dict[str, Any] = {"id": "p", "kind": "row", "status": "approved", "parts": ["R1"], "axis": "x"}


def _register(monkeypatch: pytest.MonkeyPatch, *, dy: int = 20 * MM) -> list[base.GenOptions]:
    seen: list[base.GenOptions] = []

    def fn(
        static: BoardStatic,
        placement: Placement,
        intent: Mapping[str, Any],
        entry: Mapping[str, Any],
        frozen: Mapping[int, str],
        opts: base.GenOptions,
    ) -> base.Proposal:
        seen.append(opts)
        rows = [row(static, r) for r in REFS]
        moves = tuple((i, int(placement.x[i]), int(placement.y[i]) + dy, 0) for i in rows)
        return base.Proposal(str(entry["id"]), "row", moves, (), ("a note",))

    monkeypatch.setattr(base, "_REGISTRY", {})
    base.register("row", fn)
    return seen


def _resolve(
    entry: dict[str, Any] | None = None, args: Mapping[str, Any] | None = None, **kw: Any
) -> Resolution:
    intent = {**load_intent(None), "layout_patterns": [entry or ENTRY]}
    ev = Evaluator(STATIC, PLACEMENT, ROUTING, intent, load_fab(None), default_ruleset(), {})
    return resolve_actions(ev, [{"tool": "apply_pattern", "args": args or {"entry": "p"}}], **kw)


def test_one_action_moves_every_part_and_skips_the_frozen_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _register(monkeypatch)
    res = _resolve(args={"entry": "p", "channels": ["CH2"]}, held={STATIC.footprints[row(STATIC, "R91")].key})
    assert res.ok
    (got,) = res.results
    assert len(got.moves) == MANY and len(res.moved_rows()) == MANY
    assert got.pattern == {
        "entry": "p",
        "moved": MANY,
        "skipped": [{"ref": "R91", "reason": "held"}, {"ref": "R90", "reason": "locked"}],
        "notes": ["a note"],
    }
    assert seen == [base.GenOptions(("CH2",), "skip")]


def test_members_are_not_legalised_one_by_one(monkeypatch: pytest.MonkeyPatch) -> None:
    _register(monkeypatch, dy=10 * MM)  # R1 and R2 land beside or on the parts of the other row
    res = _resolve(args={"entry": "p", "conflict": "move"})
    assert res.ok and not res.auto_legalised and not res.auto_legalise_failed
    assert res.results[0].pattern is not None and res.results[0].pattern["moved"] == MANY + 1


def test_screen_skips_a_target_on_a_part_that_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    _register(monkeypatch, dy=10 * MM)
    res = _resolve()
    block = res.results[0].pattern
    assert block is not None and block["moved"] < MANY + 1
    assert {"ref": "R1", "reason": "hard_conflict"} in block["skipped"]


def test_a_proposed_entry_is_for_a_preview_only(monkeypatch: pytest.MonkeyPatch) -> None:
    _register(monkeypatch)
    proposed = {**ENTRY, "status": "proposed"}
    refused = _resolve(proposed)
    assert refused.results[0].error is not None and refused.results[0].error.code == "pattern_not_approved"
    assert not refused.moved_rows()
    assert _resolve(proposed, preview=True).ok


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"entry": "nothing"}, "unknown_pattern"),
        ({}, "invalid_arguments"),
        ({"entry": "p", "conflict": "force"}, "invalid_arguments"),
        ({"entry": "p", "channels": "CH1"}, "invalid_arguments"),
    ],
)
def test_bad_calls(monkeypatch: pytest.MonkeyPatch, args: dict[str, Any], code: str) -> None:
    _register(monkeypatch)
    res = _resolve(args=args or {"channels": []})
    assert res.results[0].error is not None and res.results[0].error.code == code


def test_stale_entry_and_too_many_parts_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _register(monkeypatch)
    stale = {**ENTRY, "bound": {"parts": {"/gone": "sha256:" + "0" * 64}}}
    res = _resolve(stale)
    assert res.results[0].error is not None and res.results[0].error.code == "pattern_stale"
    monkeypatch.setattr(actions, "MAX_PATTERN_MOVES", 3)
    res = _resolve()
    assert res.results[0].error is not None and res.results[0].error.code == "pattern_too_large"
    assert not res.moved_rows()
