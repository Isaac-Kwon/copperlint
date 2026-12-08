"""CON-REGION: keep-in and keep-out at the limit, a region that moves with a part, wildcard parts."""

from __future__ import annotations

from typing import Any

import pytest
from con_support import MM, Part, build, con, intent_of, move_of, placed, run, run_con
from soft_board_builder import simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.con_region import ConRegion

RULE = ConRegion()
BOX = [[10, 0], [20, 0], [20, 10], [10, 10]]  # mm, board frame


def one(cx: int, cy: int = 5 * MM, **part: Any) -> Any:
    static, pl, _ = build([Part("U1", [("1", 0, 0, "N")], at=(cx, cy), **part)])
    return static, pl


@pytest.mark.parametrize("basis", ["courtyard", "pads"])
def test_keep_out_depth_is_strict_at_the_tolerance(basis: str) -> None:
    half = MM // 2 if basis == "courtyard" else 150_000  # pad boxes are 0.3 mm wide
    for tol_mm, tol in ((0.0, 0), (0.2, 200_000)):
        for extra, fires in ((-1, False), (0, False), (1, True)):
            depth = tol + extra
            if depth < 0:
                continue
            static, pl = one(10 * MM - half + depth)
            entry = con(
                "CON-REGION", components=["U1"], mode="keep_out", polygon_mm=BOX, basis=basis, tol_mm=tol_mm
            )
            vs = run_con(RULE, static, pl, entry)
            assert bool(vs) is fires, (basis, tol, extra)
            if fires:
                (v,) = vs
                assert (v.measured, v.limit, v.unit) == (depth, tol, "mm")
                assert v.discriminator == f"C1/{static.footprints[0].key}"
                assert v.limit_ref is not None and v.limit_ref.entry == "constraints/C1"
                assert v.cost is not None and v.cost > 1.0


def test_keep_in_distance_outside_is_strict() -> None:
    entry = con("CON-REGION", components=["U1"], mode="keep_in", polygon_mm=BOX, tol_mm=0)
    for extra, fires in ((-1, False), (0, False), (1, True)):
        static, pl = one(20 * MM - MM // 2 + extra)  # courtyard right edge at 20 mm + extra
        vs = run_con(RULE, static, pl, entry)
        assert bool(vs) is fires
        if fires:
            assert vs[0].measured == 1
    static, pl = one(15 * MM)
    assert run_con(RULE, static, pl, entry) == []
    static, pl = one(40 * MM)
    (v,) = run_con(RULE, static, pl, entry)
    assert v.measured == 20 * MM + MM // 2


def test_the_polygon_is_in_kicad_board_coordinates() -> None:
    static, pl = one(10 * MM)
    import dataclasses

    shifted = dataclasses.replace(static, origin=(5 * MM, 0))
    entry = con("CON-REGION", components=["U1"], mode="keep_out", polygon_mm=BOX)
    assert run_con(RULE, static, pl, entry) != []
    # the board's origin is 5 mm to the right: the part sits at file x = 15 mm, still inside the box
    assert run_con(RULE, shifted, pl, entry) != []
    far = placed(pl, move_of(pl, 0, x=4 * MM))  # file x = 9 mm: courtyard 8.5 to 9.5, outside the box
    assert run_con(RULE, shifted, far, entry) == []


def test_part_frame_follows_the_reference_part() -> None:
    # M is the module, its keep-out is 5..10 mm to its right and 1 mm either side of its x axis
    entry = con(
        "CON-REGION",
        components=["U1"],
        mode="keep_out",
        frame="part",
        relative_to="M",
        polygon_mm=[[5, -1], [10, -1], [10, 1], [5, 1]],
    )
    static, pl, _ = build(
        [Part("M", at=(0, 0)), Part("U1", [("1", 0, 0, "N")], at=(7 * MM, 0))], outline_half=100 * MM
    )
    assert len(run_con(RULE, static, pl, entry)) == 1  # inside
    # moving the module moves the region: the part is no longer in it
    assert run_con(RULE, static, placed(pl, move_of(pl, 0, x=30 * MM)), entry) == []
    assert len(run_con(RULE, static, placed(pl, move_of(pl, 0, x=30 * MM)), entry)) == 0
    # a 90 degree turn of the module swings the region away from the part ...
    turned = placed(pl, move_of(pl, 0, rot=90_000))
    assert run_con(RULE, static, turned, entry) == []
    # ... and onto a part that was outside before (the turn sends +x to -y)
    static2, pl2, _ = build(
        [Part("M", at=(0, 0)), Part("U1", [("1", 0, 0, "N")], at=(0, -7 * MM))], outline_half=100 * MM
    )
    assert run_con(RULE, static2, pl2, entry) == []
    assert len(run_con(RULE, static2, placed(pl2, move_of(pl2, 0, rot=90_000)), entry)) == 1


def test_part_frame_follows_the_reference_part_on_the_bottom() -> None:
    entry = con(
        "CON-REGION",
        components=["U1"],
        mode="keep_out",
        frame="part",
        relative_to="M",
        polygon_mm=[[5, 1], [10, 1], [10, 3], [5, 3]],
    )
    # a bottom-side module is mirrored top to bottom in its own frame: y 1..3 becomes y -3..-1
    for y, inside in ((-2, True), (2, False)):
        static, pl, _ = build(
            [Part("M", at=(0, 0), side=1), Part("U1", [("1", 0, 0, "N")], at=(7 * MM, y * MM))],
            outline_half=100 * MM,
        )
        assert bool(run_con(RULE, static, pl, entry)) is inside


def test_wildcard_excludes_the_reference_mechanical_and_unassembled_parts() -> None:
    entry = con(
        "CON-REGION",
        components=["*"],
        mode="keep_out",
        frame="part",
        relative_to="M",
        polygon_mm=[[-5, -5], [5, -5], [5, 5], [-5, 5]],
    )
    parts = [
        Part("M", at=(0, 0)),
        Part("U1", at=(MM, 0)),
        Part("H1", at=(0, MM)),
        Part("D1", at=(-MM, 0), attrs=("dnp",)),
        Part("R1", at=(0, -MM)),
        Part("U2", at=(50 * MM, 0)),
    ]
    static, pl, _ = build(parts)
    comps = {fp.key: {"role": "mechanical"} for fp in static.footprints if fp.ref == "H1"}
    facts = simple_facts(static, comps)
    vs, _ = run(RULE, static, pl, intent=intent_of(entry), facts=facts)
    assert sorted(v.refs[0] for v in vs) == ["R1", "U1"]


def test_unknowns_and_unusable_entries() -> None:
    static, pl = one(15 * MM)
    entries = [
        con("CON-REGION", "OK", components=["U1", "NOPE"], mode="keep_out", polygon_mm=BOX),
        con("CON-REGION", "FRAME", components=["U1"], mode="keep_out", frame="part", polygon_mm=BOX),
        con("CON-REGION", "FLAT", components=["U1"], mode="keep_out", polygon_mm=[[0, 0], [1, 0], [2, 0]]),
        con("CON-REGION", "MODE", components=["U1"], mode="around", polygon_mm=BOX),
        con("CON-REGION", "PTS", components=["U1"], mode="keep_out", polygon_mm=[[0, 0], [1, 0]]),
    ]
    vs, ctx = run(RULE, static, pl, intent=intent_of(*entries))
    assert [v.discriminator.split("/")[0] for v in vs] == ["OK"]
    kinds = sorted(u.kind for u in ctx.unknowns)
    assert kinds == ["CON-REGION:entry"] * 4 + ["CON-REGION:token"]


def test_a_part_without_courtyard_or_pads_is_unknown() -> None:
    static, pl, _ = build([Part("U1", at=(15 * MM, 5 * MM), half=None)])
    vs, ctx = run(
        RULE,
        static,
        pl,
        intent=intent_of(con("CON-REGION", components=["U1"], mode="keep_out", polygon_mm=BOX)),
    )
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["courtyard_missing"]


def test_fix_actions_point_out_of_or_into_the_region() -> None:
    static, pl = one(10 * MM - MM // 2 + 200_000)  # 0.2 mm into the left edge
    (v,) = run_con(RULE, static, pl, con("CON-REGION", components=["U1"], mode="keep_out", polygon_mm=BOX))
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "move_out" and fix.args["dx_mm"] == pytest.approx(-0.2)
    assert "keep-out" in RULE.hint(v)
    static, pl = one(21 * MM)
    (v,) = run_con(RULE, static, pl, con("CON-REGION", components=["U1"], mode="keep_in", polygon_mm=BOX))
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "move_inward" and fix.args["dx_mm"] == pytest.approx(-1.5)
    static, pl, _ = build([Part("U1", at=(21 * MM, 5 * MM), locked=True)])
    (v,) = run_con(RULE, static, pl, con("CON-REGION", components=["U1"], mode="keep_in", polygon_mm=BOX))
    assert RULE.fix_actions(v) == []
