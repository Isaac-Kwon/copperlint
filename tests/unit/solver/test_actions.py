"""Action resolution on the evaluator: exact poses, refusals, legalise, place_adjacent, frames."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from hard_boards import MM, Part, build, row

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import board_facts_provider, default_ruleset, load_fab, load_intent
from copperlint.rules.engine import lint
from copperlint.solver.actions import Resolution, legalise_offsets, resolve_actions
from copperlint.solver.evaluate import Evaluator

ROOT = Path(__file__).resolve().parents[3]
ORIGIN = (100 * MM, 50 * MM)


def _ev(static: BoardStatic, placement: Placement, routing: Routing | None = None, **kw: Any) -> Evaluator:
    return Evaluator(
        static,
        placement,
        routing or Routing(),
        kw.get("intent", load_intent(None)),
        kw.get("fab", load_fab(None)),
        kw.get("ruleset", default_ruleset()),
        kw.get("facts", {}),
    )


def _board(*extra: Part) -> tuple[BoardStatic, Placement, Routing]:
    parts = [
        Part("R1", w=2 * MM, h=MM, x=10 * MM, y=10 * MM),
        Part("R2", w=2 * MM, h=MM, x=-10 * MM, y=-10 * MM, rot=90_000),
        Part("R3", w=2 * MM, h=MM, x=20 * MM, y=-20 * MM, locked=True),
        *extra,
    ]
    return build(parts, origin=ORIGIN)


def _resolve(actions: Sequence[Mapping[str, Any]], **kw: Any) -> tuple[Resolution, BoardStatic]:
    static, pl, routing = _board()
    res = resolve_actions(_ev(static, pl, routing), actions, **kw)
    return res, static


def _pose(res: Resolution, static: BoardStatic, ref: str) -> tuple[int, int, int]:
    i = row(static, ref)
    f = res.final
    return int(f.x[i]), int(f.y[i]), int(f.rot[i])


# ------------------------------------------------------------------------------------------- exact poses


def test_move_to_uses_kicad_coordinates() -> None:
    res, static = _resolve(
        [{"tool": "move_to", "args": {"ref": "R1", "x_mm": 112.5, "y_mm": 47.25, "rot_deg": 90}}]
    )
    assert res.ok
    assert _pose(res, static, "R1") == (12_500_000, -2_750_000, 90_000)


def test_nudge_rotate_swap() -> None:
    res, static = _resolve(
        [
            {"tool": "nudge", "args": {"ref": "R1", "dx_mm": 1.5, "dy_mm": -0.25}},
            {"tool": "rotate", "args": {"ref": "R1", "rot_deg": 180}},
            {"tool": "swap", "args": {"ref": "R1", "target_ref": "R2"}},
        ],
        auto_legalise=False,
    )
    assert res.ok
    assert _pose(res, static, "R1") == (-10 * MM, -10 * MM, 180_000)
    assert _pose(res, static, "R2") == (11_500_000, 9_750_000, 90_000)
    assert set(res.moved_rows()) == {row(static, "R1"), row(static, "R2")}


@pytest.mark.parametrize(
    ("edge", "expected"),
    [
        ("N", (10 * MM, -49_500_000)),
        ("S", (10 * MM, 49_500_000)),
        ("W", (-49 * MM, 10 * MM)),
        ("E", (49 * MM, 10 * MM)),
    ],
)
def test_snap_to_edge(edge: str, expected: tuple[int, int]) -> None:
    res, static = _resolve(
        [{"tool": "snap_to_edge", "args": {"ref": "R1", "side": edge}}], auto_legalise=False
    )
    assert res.ok
    assert _pose(res, static, "R1")[:2] == expected


def test_lock_is_recorded_without_moving() -> None:
    res, static = _resolve([{"tool": "lock", "args": {"ref": "R1"}}])
    assert res.ok and res.locks() == (row(static, "R1"),) and res.moved_rows() == ()


# ------------------------------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    ("action", "code"),
    [
        ({"tool": "nudge", "args": {"ref": "R3", "dx_mm": 1, "dy_mm": 0}}, "locked"),
        ({"tool": "flip", "args": {"ref": "R1"}}, "flip_unsupported"),
        ({"tool": "nudge", "args": {"ref": "R9", "dx_mm": 1, "dy_mm": 0}}, "unknown_component"),
        ({"tool": "run_placer", "args": {}}, "not_implemented"),
        ({"tool": "teleport", "args": {"ref": "R1"}}, "invalid_arguments"),
        ({"tool": "legalise", "args": {"ref": "R1", "max_radius_mm": 50}}, "invalid_arguments"),
    ],
)
def test_refusals(action: Mapping[str, Any], code: str) -> None:
    res, _static = _resolve([action, {"tool": "nudge", "args": {"ref": "R1", "dx_mm": 1, "dy_mm": 0}}])
    err = res.results[0].error
    assert err is not None and err.code == code
    assert res.results[1].error is None  # later actions still resolve (preview lists every problem)


def test_held_parts_are_refused() -> None:
    static, pl, routing = _board()
    key = static.footprints[row(static, "R1")].key
    res = resolve_actions(
        _ev(static, pl, routing),
        [{"tool": "nudge", "args": {"ref": "R1", "dx_mm": 1, "dy_mm": 0}}],
        held={key},
    )
    err = res.results[0].error
    assert err is not None and err.code == "held"
    assert res.refused is err


def test_ambiguous_ref_lists_ids_and_id_wins() -> None:
    static, pl, routing = _board(Part("R1x", w=MM, x=0, y=0))
    i = row(static, "R1x")
    fps = list(static.footprints)
    fps[i] = dataclasses.replace(fps[i], ref="R1")
    static = dataclasses.replace(static, footprints=tuple(fps))
    ev = _ev(static, pl, routing)
    res = resolve_actions(ev.fork(), [{"tool": "nudge", "args": {"ref": "R1", "dx_mm": 1, "dy_mm": 0}}])
    err = res.results[0].error
    assert err is not None and err.code == "ambiguous_ref"
    assert sorted(err.ids) == sorted(fp.key for fp in static.footprints if fp.ref == "R1")
    target = static.footprints[i].key
    res = resolve_actions(
        ev.fork(), [{"tool": "nudge", "args": {"ref": "R1", "id": target, "dx_mm": 1, "dy_mm": 0}}]
    )
    assert res.ok and res.moved_rows() == (i,)


# ------------------------------------------------------------------------------------------- legalise


def test_legalise_offsets_are_rings() -> None:
    assert legalise_offsets(0) == [(0, 0)]
    ring1 = legalise_offsets(1)
    assert len(ring1) == 8 and ring1[0] == (100_000, 0)
    assert all(max(abs(dx), abs(dy)) == 100_000 for dx, dy in ring1)


def test_legalise_resolves_a_small_overlap_moving_only_its_part() -> None:
    # R5 overlaps R4 by 0.3 mm in x
    static, pl, routing = build(
        [Part("R4", w=2 * MM, h=MM, x=0, y=0), Part("R5", w=2 * MM, h=MM, x=1_700_000, y=0)], origin=ORIGIN
    )
    ev = _ev(static, pl, routing)
    assert ev.score().hard_count > 0
    res = resolve_actions(ev, [{"tool": "legalise", "args": {"ref": "R5"}}])
    assert res.ok and res.results[0].legalised
    assert res.evaluator.score().hard_count == 0
    r4, r5 = row(static, "R4"), row(static, "R5")
    f = res.final
    assert (int(f.x[r4]), int(f.y[r4])) == (0, 0)
    assert max(abs(int(f.x[r5]) - 1_700_000), abs(int(f.y[r5]))) <= 400_000


def test_auto_legalise_after_a_move_into_another_part() -> None:
    static, pl, routing = _board()
    ev = _ev(static, pl, routing)
    # put R1 on top of R2 (same centre)
    res = resolve_actions(ev, [{"tool": "move_to", "args": {"ref": "R1", "x_mm": 90, "y_mm": 40}}])
    assert res.ok
    assert res.auto_legalised == (row(static, "R1"),)
    assert res.evaluator.score().hard_count == 0


# ------------------------------------------------------------------------------------------- real board


@pytest.fixture(scope="module")
def n0183() -> tuple[Any, Mapping[str, Any]]:
    path = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"
    text = path.read_text(encoding="utf-8")
    read = parse_board(text)
    intent = load_intent(None)
    facts = board_facts_provider(text, read)(read.static, read.placement, read.routing, intent)
    return read, facts


TIGHT = default_ruleset().with_param_overrides(["PROX-DECAP.max_distance_mm=1.0"])
"""The fixture's decaps all sit within the default limit; a tight limit gives findings to fix."""


def _report(
    read: Any, facts: Mapping[str, Any], placement: Placement, ruleset: Any = None
) -> Mapping[str, Any]:
    return lint(
        read.static,
        placement,
        read.routing,
        load_intent(None),
        load_fab(None),
        ruleset or default_ruleset(),
        facts=facts,
    )


def test_place_adjacent_fixes_the_decoupling_finding_deterministically(
    n0183: tuple[Any, Mapping[str, Any]],
) -> None:
    read, facts = n0183
    before = _report(read, facts, read.placement, TIGHT)
    hit = [v for v in before["body"]["violations"] if v["rule"] == "PROX-DECAP"]
    assert hit
    fix = hit[0]["fix"][0]
    assert fix["tool"] == "place_adjacent"
    poses = []
    for _ in range(2):
        ev = _ev(read.static, read.placement, read.routing, facts=facts, ruleset=TIGHT)
        res = resolve_actions(ev, [fix])
        assert res.ok
        poses.append(
            tuple(
                (int(res.final.x[i]), int(res.final.y[i]), int(res.final.rot[i])) for i in range(res.final.n)
            )
        )
    assert poses[0] == poses[1]
    after = _report(read, facts, res.final, TIGHT)
    assert after["body"]["summary"]["hard"] <= before["body"]["summary"]["hard"]
    refs = set(hit[0]["refs"])
    assert not [
        v for v in after["body"]["violations"] if v["rule"] == "PROX-DECAP" and set(v["refs"]) == refs
    ]


def test_action_at_violation_point_lands_at_the_reported_kicad_coordinate(
    n0183: tuple[Any, Mapping[str, Any]],
) -> None:
    read, facts = n0183
    rep = _report(read, facts, read.placement)
    ox, oy = read.static.origin

    def away(v: Mapping[str, Any]) -> bool:  # the point is not where the part already is
        i = row(read.static, v["refs"][0])
        at = (round(v["at_mm"][0] * MM), round(v["at_mm"][1] * MM))
        return at != (int(read.placement.x[i]) + ox, int(read.placement.y[i]) + oy)

    v = next(v for v in rep["body"]["violations"] if v.get("at_mm") and v.get("refs") and away(v))
    x_mm, y_mm = v["at_mm"]
    ref = v["refs"][0]
    ev = _ev(read.static, read.placement, read.routing, facts=facts)
    res = resolve_actions(
        ev, [{"tool": "move_to", "args": {"ref": ref, "x_mm": x_mm, "y_mm": y_mm}}], auto_legalise=False
    )
    assert res.ok
    i = row(read.static, ref)
    after = _report(read, facts, res.final)
    assert (int(res.final.x[i]) + ox, int(res.final.y[i]) + oy) == (round(x_mm * MM), round(y_mm * MM))
    assert after["body"]["state_hash"] != rep["body"]["state_hash"]


# -------------------------------------------------------------------------------------- pack_and_lock_group


def _pack_board() -> tuple[BoardStatic, Placement, Routing]:
    parts = [
        Part("U1", w=4 * MM, h=4 * MM, x=0, y=0),
        Part("C1", w=MM, h=MM // 2, x=15 * MM, y=0),
        Part("C2", w=MM, h=MM // 2, x=-15 * MM, y=5 * MM),
        Part("C3", w=MM, h=MM // 2, x=0, y=-15 * MM, locked=True),
    ]
    return build(parts, origin=ORIGIN)


def test_pack_and_lock_group_packs_in_place_and_returns_locks() -> None:
    static, pl, routing = _pack_board()
    act = {"tool": "pack_and_lock_group", "args": {"who": "U1", "members": ["C1", "C2"], "lock": True}}
    res = resolve_actions(_ev(static, pl, routing), [act])
    assert res.ok
    assert res.locks() == tuple(sorted(row(static, r) for r in ("U1", "C1", "C2")))
    u1 = row(static, "U1")
    for ref in ("C1", "C2"):
        i = row(static, ref)
        d = max(
            abs(int(res.final.x[i]) - int(res.final.x[u1])), abs(int(res.final.y[i]) - int(res.final.y[u1]))
        )
        assert d < 5 * MM
    assert int(res.final.x[u1]) == int(pl.x[u1])
    again = resolve_actions(_ev(static, pl, routing), [act])
    assert again.final.x.tolist() == res.final.x.tolist()
    nolock = resolve_actions(
        _ev(static, pl, routing), [{"tool": "pack_and_lock_group", "args": {"who": "U1", "members": ["C1"]}}]
    )
    assert nolock.ok and nolock.locks() == ()


def test_pack_and_lock_group_refuses_a_frozen_member_and_bad_arguments() -> None:
    static, pl, routing = _pack_board()
    res = resolve_actions(
        _ev(static, pl, routing), [{"tool": "pack_and_lock_group", "args": {"who": "U1", "members": ["C3"]}}]
    )
    assert res.refused is not None and res.refused.code == "locked"
    held = resolve_actions(
        _ev(static, pl, routing),
        [{"tool": "pack_and_lock_group", "args": {"who": "U1", "members": ["C1"]}}],
        held=[static.footprints[row(static, "C1")].key],
    )
    assert held.refused is not None and held.refused.code == "held"
    bad = resolve_actions(_ev(static, pl, routing), [{"tool": "pack_and_lock_group", "args": {"who": "U1"}}])
    assert bad.results[0].error is not None and bad.results[0].error.code == "invalid_arguments"
