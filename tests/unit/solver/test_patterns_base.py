"""The generator interface: registry, frozen parts, fixed order, HARD screening and the action form."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from hard_boards import MM, Part, build, row, smd_pad

from copperlint.core.model import BoardStatic, Placement
from copperlint.core.units import mm_to_nm
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.patterns import base

ORIGIN = (100 * MM, 50 * MM)
STATIC, PLACEMENT, ROUTING = build(
    [
        Part("R1", pads=(smd_pad("1", 0, 0),), x=10 * MM, y=10 * MM),
        Part("R2", pads=(smd_pad("1", 0, 0),), x=20 * MM, y=10 * MM),
        Part("R3", pads=(smd_pad("1", 0, 0),), x=30 * MM, y=10 * MM),
        Part("R4", pads=(smd_pad("1", 0, 0),), x=40 * MM, y=10 * MM, locked=True),
        Part("R5", pads=(smd_pad("1", 0, 0),), x=-10 * MM, y=-10 * MM),
    ],
    origin=ORIGIN,
)
ROWS = {ref: row(STATIC, ref) for ref in ("R1", "R2", "R3", "R4", "R5")}
ENTRY = {"id": "p", "kind": "row", "status": "proposed", "parts": ["R1"], "axis": "x"}


def _intent(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"layout_patterns": list(entries or (ENTRY,))}


def _moves(*targets: tuple[str, int, int]) -> tuple[tuple[int, int, int, int], ...]:
    return tuple((ROWS[ref], x * MM, y * MM, 0) for ref, x, y in targets)


def _register(monkeypatch: pytest.MonkeyPatch, *targets: tuple[str, int, int]) -> None:
    def fn(
        static: BoardStatic,
        placement: Placement,
        intent: Mapping[str, Any],
        entry: Mapping[str, Any],
        frozen: Mapping[int, str],
        opts: base.GenOptions,
    ) -> base.Proposal:
        return base.Proposal(str(entry["id"]), "row", _moves(*targets), (), ("note",))

    monkeypatch.setattr(base, "_REGISTRY", {})
    base.register("row", fn)


def test_generate_keeps_frozen_parts_and_orders_the_result(monkeypatch: pytest.MonkeyPatch) -> None:
    _register(monkeypatch, ("R3", 30, 20), ("R4", 40, 20), ("R2", 20, 10), ("R1", 10, 20), ("R5", 0, 0))
    got = base.generate(STATIC, PLACEMENT, _intent(), "p", {ROWS["R5"]: "held"})
    assert [STATIC.footprints[m[0]].ref for m in got.moves] == sorted(
        ["R1", "R3"], key=lambda r: STATIC.footprints[ROWS[r]].key
    )
    assert [(s.ref, s.reason) for s in got.skipped] == [("R5", "held"), ("R4", "locked")]
    assert got == base.generate(STATIC, PLACEMENT, _intent(), "p", {ROWS["R5"]: "held"})


def test_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _register(monkeypatch)
    with pytest.raises(base.PatternError, match="unknown_pattern"):
        base.generate(STATIC, PLACEMENT, _intent(), "nothing", {})
    with pytest.raises(base.PatternError, match="pattern_unsupported"):
        base.generate(STATIC, PLACEMENT, _intent({**ENTRY, "kind": "tidy"}), "p", {})
    with pytest.raises(ValueError, match="already registered"):
        base.register("row", base._REGISTRY["row"])  # pyright: ignore[reportPrivateUsage]


def test_applicable_needs_approval_except_for_a_preview() -> None:
    assert base.require_applicable(STATIC, _intent(), "p", preview=True)["id"] == "p"
    with pytest.raises(base.PatternError, match="pattern_not_approved"):
        base.require_applicable(STATIC, _intent(), "p", preview=False)
    stale = {**ENTRY, "status": "approved", "bound": {"parts": {"/gone": "sha256:" + "0" * 64}}}
    with pytest.raises(base.PatternError, match="pattern_stale"):
        base.require_applicable(STATIC, _intent(stale), "p", preview=False)


def test_screen_drops_illegal_targets_until_none_is_left() -> None:
    ev = Evaluator(STATIC, PLACEMENT, ROUTING, load_intent(None), load_fab(None), default_ruleset(), {})
    before = ev.snapshot()
    # R1 lands on the locked R4; R2 then lands on R1, which stays; R3 leaves the outline; R5 is fine
    moves = _moves(("R1", 40, 10), ("R2", 10, 10), ("R3", 500, 10), ("R5", -20, -20))
    proposal = base.Proposal("p", "row", moves, ())
    got = base.screen(ev, proposal)
    assert [STATIC.footprints[m[0]].ref for m in got.moves] == ["R5"]
    assert {(s.ref, s.reason) for s in got.skipped} == {
        ("R1", "hard_conflict"),
        ("R2", "hard_conflict"),
        ("R3", "outside_outline"),
    }
    assert ev.snapshot() == before
    forced = base.screen(ev, proposal, "move")
    assert sorted(STATIC.footprints[m[0]].ref for m in forced.moves) == ["R1", "R2", "R5"]


def test_moved_parts_may_take_each_others_places() -> None:
    ev = Evaluator(STATIC, PLACEMENT, ROUTING, load_intent(None), load_fab(None), default_ruleset(), {})
    proposal = base.Proposal("p", "row", _moves(("R1", 20, 10), ("R2", 10, 10)), ())
    assert base.screen(ev, proposal) == proposal


def test_actions_round_trip_exactly() -> None:
    proposal = base.Proposal("p", "row", ((ROWS["R1"], 1_234_567, -7_000_001, 90_500),), ())
    [action] = base.to_actions(STATIC, proposal)
    args = action["args"]
    assert action["tool"] == "move_to"
    assert args["id"] == STATIC.footprints[ROWS["R1"]].key
    assert mm_to_nm(args["x_mm"]) - ORIGIN[0] == 1_234_567
    assert mm_to_nm(args["y_mm"]) - ORIGIN[1] == -7_000_001
    assert args["rot_deg"] == 90.5
