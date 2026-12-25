"""PART-AD on a ``split_at_boundary`` partition without ``region_mm``: measured by the split outline."""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Any

import numpy as np
from part_ad_support import random_move
from soft_board_builder import MM, Part, build, check_deltas, move_of, placed, run, simple_facts
from test_part_ad import RULE, by_kind, entry

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import gnd_policy as gp
from copperlint.rules.builtin import part_ad as pa


def split(pid: str, kind: str, comps: Sequence[str], **kw: Any) -> dict[str, Any]:
    e = entry(pid, kind, comps, **kw)
    e["ground_policy"] = "split_at_boundary"
    return e


def corners() -> list[Part]:
    """Four analog parts (2 x 2 mm courtyards) at the corners of a 20 mm square: four clusters (every gap is
    18 mm), and one split outline, the square from -1 to 21 mm."""
    return [
        Part(f"A{i + 1}", [("1", 0, 0, f"AN{i + 1}")], at=at, half=(MM, MM))
        for i, at in enumerate(((0, 0), (20 * MM, 0), (0, 20 * MM), (20 * MM, 20 * MM)))
    ]


ANALOG = ["A1", "A2", "A3", "A4"]


def split_board(policy: str = "split_at_boundary") -> tuple[BoardStatic, Placement, dict[str, Any]]:
    """D1 sits between the analog parts and its net OUTX leaves to D2 on the right; DBUS runs from D3 below to
    D4 above, straight through the middle at x = 10 mm."""
    parts = [
        *corners(),
        Part("D1", [("1", 0, 0, "OUTX")], at=(10 * MM, 10 * MM), half=(MM, MM)),
        Part("D2", [("1", 0, 0, "OUTX")], at=(40 * MM, 10 * MM)),
        Part("D3", [("1", 0, 0, "DBUS")], at=(10 * MM, -10 * MM)),
        Part("D4", [("1", 0, 0, "DBUS")], at=(10 * MM, 30 * MM)),
    ]
    static, pl, _ = build(parts)
    ana = entry("ANA", "analog", ANALOG)
    ana["ground_policy"] = policy
    return static, pl, {"partitions": [ana, entry("DIG", "digital", ["D1", "D2", "D3", "D4"])]}


def found(vs: Sequence[Any], pid: str = "ANA") -> list[tuple[str, tuple[str, ...], int]]:
    return [(v.discriminator, v.refs, v.measured) for v in vs if v.extra["partition"] == pid]


def test_parts_and_copper_between_the_clusters_are_inside_the_split_outline() -> None:
    static, pl, intent = split_board()
    vs, ctx = run(RULE, static, pl, intent=intent)
    assert found(vs) == [
        ("intruder:ANA", ("D1",), 12 * MM),  # the way out of the -1 .. 21 mm square: 12 mm either side
        ("net:DBUS:ANA", ("D3", "D4"), 22 * MM),  # y from -1 to 21 mm
        ("net:OUTX:ANA", ("D1", "D2"), 11 * MM),  # x from D1's pad at 10 mm to the outline at 21 mm
    ]
    assert [u.kind for u in ctx.unknowns if u.kind.startswith("PART-AD")] == []
    # the same partition without a split ground is measured by the hull of each cluster: nothing between them
    solid, _ = run(RULE, *split_board("solid_partitioned")[:2], intent=split_board("solid_partitioned")[2])
    assert found(solid) == []


def test_the_region_is_the_outline_gnd_policy_walks() -> None:
    static, pl, intent = split_board()
    facts = simple_facts(static)
    zones = pa.zone_regions(static, pl, intent, RuleContext("PART-AD", 1.0, {}, facts=facts))
    region = dict((sp.pid, reg) for sp, reg in zones)["ANA"]
    policy, outline = gp.policy_regions(static, pl, intent, RuleContext("GND-POLICY", 1.0, {}, facts=facts))[
        "ANA"
    ]
    assert policy == "split_at_boundary" and region is outline  # equal hulls give the same object
    assert region is not None and len(region.hulls) == 1
    pts = sorted((int(x), int(y)) for x, y in region.hulls[0].pts.tolist())
    assert pts == [(-MM, -MM), (-MM, 21 * MM), (21 * MM, -MM), (21 * MM, 21 * MM)]


def test_a_part_inside_gets_a_move_out_that_clears_the_region() -> None:
    from copperlint.mcp.tools import check_actions

    static, pl, intent = split_board()
    vs, _ = run(RULE, static, pl, intent=intent)
    (intr,) = by_kind(vs, "intruder:ANA")
    # 12 mm out, 0.01 mm margin, and the target x (-2.01 mm) rounded away from the region onto the 0.1 mm grid
    assert (intr.extra["dx"], intr.extra["dy"]) == (-12_100_000, 0)
    fixes = RULE.fix_actions(intr)
    assert [(f.tool, dict(f.args)) for f in fixes] == [
        ("move_out", {"ref": "D1", "dx_mm": -12.1, "dy_mm": 0.0}),
        ("adjust_region", {"region": "ANA", "ref": "D1"}),
    ]
    check_actions([{"tool": "move_out", "args": dict(fixes[0].args)}])  # the MCP action schema accepts it
    row = [fp.ref for fp in static.footprints].index("D1")
    after = placed(pl, move_of(pl, row, x=int(pl.x[row]) + intr.extra["dx"], y=int(pl.y[row])))
    assert by_kind(run(RULE, static, after, intent=intent)[0], "intruder:ANA") == []
    # a net ending on that part cannot be rerouted out of the region: its finding names the part; the move
    # comes once, from the intruder finding
    (outx,) = [v for v in vs if v.discriminator == "net:OUTX:ANA"]
    assert [dict(h) for h in outx.extra["inside"]] == [
        {"ref": "D1", "locked": False, "dx": -12_100_000, "dy": 0, "intruder": True}
    ]
    hint = RULE.hint(outx)
    assert "D1 is placed inside the region" in hint and "move D1 out of the region" in hint
    assert RULE.fix_actions(outx) == []
    # a net that only passes through names no part and keeps its own fix
    (dbus,) = [v for v in vs if v.discriminator == "net:DBUS:ANA"]
    assert list(dbus.extra["inside"]) == [] and RULE.hint(dbus).endswith("(its ratsnest runs there).")
    assert [f.tool for f in RULE.fix_actions(dbus)] == ["run_placer"]


def unassigned_inside(lock: bool = False) -> tuple[BoardStatic, Placement, dict[str, Any]]:
    """``split_board`` with D1 in no partition: it intrudes nowhere, but OUTX (to digital D2) ends on it."""
    static, pl, intent = split_board()
    intent["partitions"][1]["components"] = ["D2", "D3", "D4"]
    if lock:
        row = [fp.ref for fp in static.footprints].index("D1")
        locked = np.zeros(len(static.footprints), dtype=np.bool_)
        locked[row] = True
        pl = Placement(pl.x, pl.y, pl.rot, pl.side, locked, pl.outline)
    return static, pl, intent


def test_a_part_that_is_no_intruder_gets_its_move_from_the_net_finding() -> None:
    static, pl, intent = unassigned_inside()
    vs, _ = run(RULE, static, pl, intent=intent)
    assert by_kind(vs, "intruder:ANA") == []
    (outx,) = [v for v in vs if v.discriminator == "net:OUTX:ANA"]
    assert [dict(h) for h in outx.extra["inside"]] == [
        {"ref": "D1", "locked": False, "dx": -12_100_000, "dy": 0, "intruder": False}
    ]
    assert [(f.tool, dict(f.args)) for f in RULE.fix_actions(outx)] == [
        ("move_out", {"ref": "D1", "dx_mm": -12.1, "dy_mm": 0.0}),
        ("adjust_region", {"region": "ANA", "ref": "D1"}),
    ]


def test_a_locked_part_inside_is_named_and_not_moved() -> None:
    static, pl, intent = split_board()
    row = [fp.ref for fp in static.footprints].index("D1")
    locked = np.zeros(len(static.footprints), dtype=np.bool_)
    locked[row] = True
    pl = Placement(pl.x, pl.y, pl.rot, pl.side, locked, pl.outline)
    vs, _ = run(RULE, static, pl, intent=intent)
    (intr,) = by_kind(vs, "intruder:ANA")
    assert [f.tool for f in RULE.fix_actions(intr)] == ["adjust_region"]
    (outx,) = [v for v in vs if v.discriminator == "net:OUTX:ANA"]
    assert outx.extra["inside"][0]["locked"] is True
    assert "D1 locked: only a person moves a locked part" in RULE.hint(outx)
    # not an intruder: the net finding itself names it, and only the intent can change
    static, pl, intent = unassigned_inside(lock=True)
    (outx,) = [v for v in run(RULE, static, pl, intent=intent)[0] if v.discriminator == "net:OUTX:ANA"]
    assert "D1 locked" in RULE.hint(outx)
    assert [f.tool for f in RULE.fix_actions(outx)] == ["adjust_region"]


def test_a_boundary_part_is_measured_to_the_split_outline() -> None:
    # B1's courtyard (1 x 1 mm) starts 0.5 mm right of the outline at x = 21 mm, half way up; no digital
    # partition, so only the distance to the own outline counts
    parts = [*corners(), Part("B1", [("1", 0, 0, "AN2")], at=(22 * MM, 10 * MM))]
    static, pl, _ = build(parts)
    on_split = {"partitions": [split("ANA", "analog", ANALOG, boundary=["B1"])]}
    assert by_kind(run(RULE, static, pl, intent=on_split)[0], "boundary:") == []
    # by the cluster hulls the nearest is A2's, 8.5 mm away
    solid = {"partitions": [entry("ANA", "analog", ANALOG, boundary=["B1"])]}
    (v,) = by_kind(run(RULE, static, pl, intent=solid)[0], "boundary:")
    assert v.measured > 8 * MM


def test_one_component_makes_a_split_outline() -> None:
    parts = [
        Part("A1", [("1", 0, 0, "AN1")], at=(0, 0), half=(2 * MM, 2 * MM)),
        Part("D1", [("1", 0, 0, "DN")], at=(2 * MM, 0)),
        Part("D2", [("1", 0, 0, "DM")], at=(30 * MM, 0)),
    ]
    static, pl, _ = build(parts)
    intent = {"partitions": [split("ANA", "analog", ["A1"]), entry("DIG", "digital", ["D1", "D2"])]}
    vs, ctx = run(RULE, static, pl, intent=intent)
    assert found(vs) == [("intruder:ANA", ("D1",), MM // 2)]
    assert [u.kind for u in ctx.unknowns if u.kind.startswith("PART-AD")] == []


def test_a_component_the_other_partition_claims_shapes_the_outline_and_does_not_intrude() -> None:
    # D1 is listed in both: PART-AD keeps it in DIG (the first id), and the pour still splits around it
    static, pl, intent = split_board()
    intent["partitions"][0]["components"] = [*ANALOG, "D1"]
    intent["partitions"][0]["id"] = "ZANA"  # sorted after DIG, so DIG claims D1
    vs, ctx = run(RULE, static, pl, intent=intent)
    assert by_kind(vs, "intruder:ZANA") == []
    # OUTX ends on D1, inside the outline D1 itself shapes: no move clears it, so it is named apart and only
    # the intent is to change
    (outx,) = [v for v in vs if v.discriminator == "net:OUTX:ZANA"]
    assert list(outx.extra["inside"]) == [] and list(outx.extra["shapes"]) == ["D1"]
    assert "D1 is listed among the components of ZANA and shapes its outline" in RULE.hint(outx)
    assert "move D1" not in RULE.hint(outx)
    assert [(f.tool, dict(f.args)) for f in RULE.fix_actions(outx)] == [
        ("adjust_region", {"region": "ZANA", "ref": "D1"})
    ]
    assert "PART-AD:overlapping_partitions" in [u.kind for u in ctx.unknowns]


def test_full_equals_sum_of_deltas_on_a_split_partition() -> None:
    static, pl, intent = split_board()
    rng = random.Random(7)
    n = len(static.footprints)
    for _ in range(40):
        moves = []
        cur = pl
        for _ in range(rng.randint(1, 6)):
            mv = random_move(rng, cur, n)
            moves.append(mv)
            cur = placed(cur, mv)
        check_deltas(RULE, static, pl, moves, intent=intent)
