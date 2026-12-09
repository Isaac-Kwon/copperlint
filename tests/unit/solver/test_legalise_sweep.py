"""Legalise: the rotation sweep, its orientation limits, the failure flag, and unchanged poses for parts that
start off the board."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

from hard_boards import MM, Part, build, rect, row

from copperlint.core.model import Outline
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import board_facts_provider, default_ruleset, load_fab, load_intent
from copperlint.solver.actions import resolve_actions
from copperlint.solver.evaluate import Evaluator

ROOT = Path(__file__).resolve().parents[3]
STRIP = Outline(rect(-20 * MM, -900_000, 20 * MM, 900_000))
"""1.8 mm tall: a 3 x 1 mm part fits lying down and not standing up."""


def _strip(intent: dict[str, Any] | None = None) -> tuple[Evaluator, Any]:
    static, pl, routing = build(
        [
            Part("A1", w=3 * MM, h=MM, x=0, y=0),
            Part("B1", w=3 * MM, h=MM, x=500_000, y=0, rot=90_000),
        ],
        outline=STRIP,
    )
    # B1 is 3 x 1 mm turned a quarter: standing, it overlaps A1 and is 3 mm tall in a 1.8 mm strip.
    ev = Evaluator(static, pl, routing, intent or load_intent(None), load_fab(None), default_ruleset(), {})
    return ev, static


def test_legalise_turns_a_part_when_no_site_works_as_it_is() -> None:
    ev, static = _strip()
    b = row(static, "B1")
    assert ev.score().hard_count > 0
    res = resolve_actions(ev, [{"tool": "legalise", "args": {"ref": "B1"}}], auto_legalise=False)
    r = res.results[0]
    assert res.ok and r.legalised and not r.legalise_failed
    assert res.evaluator.score().hard_count == 0
    assert int(res.final.rot[b]) in (0, 180_000)
    assert res.legalise_failed_rows() == ()


def test_the_sweep_respects_orientation_intent() -> None:
    pinned = {
        "constraints": [
            {
                "id": "o1",
                "kind": "CON-ORIENT",
                "status": "approved",
                "components": ["B1"],
                "allowed_rot_deg": [90],
            }
        ]
    }
    ev, static = _strip(pinned)
    b = row(static, "B1")
    res = resolve_actions(ev, [{"tool": "legalise", "args": {"ref": "B1"}}], auto_legalise=False)
    r = res.results[0]
    assert r.legalise_failed and not r.legalised
    assert int(res.final.rot[b]) == 90_000
    assert res.legalise_failed_rows() == (b,)


def test_a_part_tied_to_another_rotation_is_not_turned() -> None:
    tied = {
        "constraints": [
            {
                "id": "o2",
                "kind": "CON-ORIENT",
                "status": "approved",
                "components": ["B1"],
                "relative_to": "A1",
                "delta_deg": [90],
            }
        ]
    }
    ev, static = _strip(tied)
    res = resolve_actions(ev, [{"tool": "legalise", "args": {"ref": "B1"}}], auto_legalise=False)
    assert res.results[0].legalise_failed
    assert int(res.final.rot[row(static, "B1")]) == 90_000


def test_a_site_at_the_current_rotation_wins_over_a_turn() -> None:
    static, pl, routing = build(
        [Part("A1", w=2 * MM, h=MM, x=0, y=0), Part("B1", w=2 * MM, h=MM, x=1_700_000, y=0)]
    )
    ev = Evaluator(static, pl, routing, load_intent(None), load_fab(None), default_ruleset(), {})
    res = resolve_actions(ev, [{"tool": "legalise", "args": {"ref": "B1"}}])
    assert int(res.final.rot[row(static, "B1")]) == 0 and res.results[0].legalised


# ----------------------------------------------------------------------------- parts that start off the board

PINNED = {
    "C1": (24_430_000, -6_400_000, 270_000),
    "C2": (28_900_000, -17_600_000, 180_000),
    "U1": (32_000_000, -30_000_000, 90_000),
    "U2": (32_000_000, -27_000_000, 90_000),
    "U4": (32_000_000, -24_000_000, 90_000),
    "Y1": (32_000_000, -21_000_000, 180_000),
}
"""Final poses of the scenario below, recorded before the site search was sped up (same on every run). C1
moved once since: its old site put its plated pad 1 on C9's pad (a HARD-PAD-SHORT)."""


def _off_board() -> tuple[Evaluator, Any, list[dict[str, Any]], list[int]]:
    path = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"
    text = path.read_text(encoding="utf-8")
    read = parse_board(text)
    intent = load_intent(None)
    facts = board_facts_provider(text, read)(read.static, read.placement, read.routing, intent)
    st, p = read.static, read.placement
    free = [i for i in range(p.n) if not p.locked[i]]
    sel = free[:6]
    x, y = p.x.copy(), p.y.copy()
    pts = p.outline.outer.pts
    for k, i in enumerate(sel):
        x[i] = int(pts[:, 0].max()) + 3_000_000
        y[i] = int(pts[:, 1].min()) + k * 3_000_000
    ev = Evaluator(
        st, dataclasses.replace(p, x=x, y=y), read.routing, intent, load_fab(None), default_ruleset(), facts
    )
    refs = [st.footprints[i].ref for i in sel]
    acts: list[dict[str, Any]] = [
        {"tool": "nudge", "args": {"ref": r, "dx_mm": -1, "dy_mm": 0}} for r in refs[:4]
    ]
    acts.append(
        {"tool": "place_adjacent", "args": {"ref": refs[4], "target_ref": st.footprints[free[10]].ref}}
    )
    acts.append({"tool": "legalise", "args": {"ref": refs[5]}})
    return ev, st, acts, sel


def test_parts_that_start_off_the_board_end_where_they_always_did() -> None:
    results = []
    for _ in range(2):
        ev, st, acts, sel = _off_board()
        res = resolve_actions(ev.fork(), acts)
        assert res.ok
        f = res.final
        results.append(
            (
                {st.footprints[i].ref: (int(f.x[i]), int(f.y[i]), int(f.rot[i])) for i in sel},
                res.auto_legalised,
                res.auto_legalise_failed,
                res.legalise_failed_rows(),
            )
        )
    assert results[0] == results[1]
    assert results[0][0] == PINNED
    assert results[0][3] == tuple(sorted(results[0][2]))
