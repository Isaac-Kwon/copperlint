"""Agent-facing results: failed legalise at the top level, the decoupling home IC, stale routing marks, and
opening a board that is already open."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from copperlint.daemon.board import BoardSession

from .boards import offline_session

HUMAN = "cli"


def _pose(s: BoardSession, ref: str) -> tuple[float, float]:
    c = next(c for c in s.components() if c["ref"] == ref)
    b = c["bbox_mm"]
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _move(ref: str, x: float, y: float) -> list[dict[str, Any]]:
    return [{"tool": "move_to", "args": {"ref": ref, "x_mm": x, "y_mm": y}}]


def _free_spot(s: BoardSession, ref: str, near: str) -> tuple[float, float]:
    """A point 3 to 12 mm from ``near`` where ``ref`` adds no HARD finding."""
    cx, cy = _pose(s, near)
    for r in range(3, 13):
        for dx, dy in ((r, 0), (-r, 0), (0, r), (0, -r), (r, r), (-r, r), (r, -r), (-r, -r)):
            view = s.preview(_move(ref, cx + dx, cy + dy), None, False)
            if not view["would_raise_hard"] and view["score_after"]["hard"] == view["score_before"]["hard"]:
                return cx + dx, cy + dy
    raise AssertionError("no free spot")


def test_a_preview_says_at_the_top_when_a_part_could_not_be_legalised(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        x, y = _pose(s, "C3")
        calm = s.preview([{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.1, "dy_mm": 0}}], None, True)
        assert calm["legalise_failed"] is False and calm["legalise_failed_refs"] == []
        far = s.preview(_move("C3", x + 200.0, y), None, True)
        assert far["legalise_failed"] is True and far["legalise_failed_refs"] == ["C3"]
        assert far["resolved"][0]["legalise_failed"] is True
    finally:
        s.close()


def test_decap_serves_names_the_ic_it_was_placed_for(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        rows = {r["cap"]: r for r in s.facts()["decap_serves"]}
        assert rows["C3"]["ic"] == "U1" and "home_ic" not in rows["C3"]
        fx, fy = _free_spot(s, "C3", "U2")
        assert s.apply(_move("C3", fx, fy), None, None, False, HUMAN)["applied"]
        rows = {r["cap"]: r for r in s.facts()["decap_serves"]}
        assert rows["C3"]["ic"] == "U2"  # it is nearest to U2 now ...
        assert (
            rows["C3"]["home_ic"] == "U1" and rows["C3"]["home_pin"] == "U1.20"
        )  # ... but was placed for U1
        assert rows["C3"]["home_distance_mm"] < 5
        assert "home_ic" not in rows["C4"]
    finally:
        s.close()


def test_a_far_decap_lists_the_ics_on_its_net() -> None:
    from copperlint.io.kicad_file.reader import load_board
    from copperlint.pipeline import default_ruleset, facts_from_fields, load_fab, load_intent
    from copperlint.rules.builtin.prox_decap import serving
    from copperlint.solver.evaluate import Evaluator

    from .boards import FIXTURE

    read = load_board(FIXTURE)
    static, intent = read.static, load_intent(None)
    facts = facts_from_fields(static, read.placement, read.routing, intent)
    ev = Evaluator(static, read.placement, read.routing, intent, load_fab(None), default_ruleset(), facts)
    ctx = ev.context("PROX-DECAP")
    assert ctx is not None
    rows = {r["cap"]: r for r in serving(static, read.placement, intent, ctx)}
    assert "net_ics" not in rows["C3"]  # fine where it is: nothing to choose
    i = static.index[rows["C3"]["cap_id"]]
    far = read.placement.with_pose(i, x=int(read.placement.x[i]) + 60_000_000)
    row = {r["cap"]: r for r in serving(static, far, intent, ctx)}["C3"]
    assert row["status"] == "out_of_reach"
    assert row["net_ics"] == sorted(row["net_ics"], key=lambda r: r != row["ic"])  # nearest first
    assert {"U1", "U2", "U3"} <= set(row["net_ics"])


def test_stale_routing_marks_routing_findings_on_moved_parts_only(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        info = s.info()
        assert info["moved_refs"] == [] and "TOMBSTONE" in info["routing_rules"]
        placement = s._placement_of(s._live)  # pyright: ignore[reportPrivateUsage, reportArgumentType]
        fake = [
            {"id": "TOMBSTONE:a", "rule": "TOMBSTONE", "refs": ["C3"], "cost": 1.5},
            {"id": "TOMBSTONE:b", "rule": "TOMBSTONE", "refs": ["C4"], "cost": 2.0},
            {"id": "PROX-CRIT:c", "rule": "PROX-CRIT", "refs": ["C3"], "cost": 4.0},
        ]
        assert s._stale_routing(placement, fake) is None  # pyright: ignore[reportPrivateUsage]
        fx, fy = _free_spot(s, "C3", "C3")
        assert s.apply(_move("C3", fx, fy), None, None, False, HUMAN)["applied"]
        assert s.info()["moved_refs"] == ["C3"]
        placement = s._placement_of(s._live)  # pyright: ignore[reportPrivateUsage, reportArgumentType]
        got = s._stale_routing(placement, fake)  # pyright: ignore[reportPrivateUsage]
        assert got == {"count": 1, "cost": 1.5, "refs": ["C3"], "ids": ["TOMBSTONE:a"]}
        view = s.preview(_move("C3", fx + 0.5, fy), None, True)
        assert "stale_routing" not in view or view["stale_routing"]["refs"] == ["C3"]
    finally:
        s.close()
