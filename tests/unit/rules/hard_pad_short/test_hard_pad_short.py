"""HARD-PAD-SHORT: a plated through-hole pad on the copper of another part's pad on another net."""

from __future__ import annotations

import random
from dataclasses import replace
from typing import Any

import pytest
from hard_boards import MM, Part, build, move_of, pose_after, row, run, smd_pad, tht_pad, totals

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Pad, PadKind, PadShape, Routing
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.rules.base import Move
from copperlint.rules.builtin.hard_pad_short import HardPadShort
from copperlint.solver.evaluate import Evaluator, HardFindings

RULE = HardPadShort()


def net(pad: Pad, name: str | None) -> Pad:
    return replace(pad, net=name)


def tht_on_smd(
    *,
    dx: int = 0,
    j_net: str | None = "GND",
    u_net: str | None = "+5V",
    u_side: int = 1,
    j_courtyard: bool = True,
) -> Any:
    """J1 (top) with a 0.8 mm round plated pad 1 at its origin; U3 with a 0.4 mm square SMD pad 1 at its
    origin, ``dx`` to the right of J1, on ``u_side``."""
    return build(
        [
            Part("J1", 3 * MM, pads=(net(tht_pad("1", 0, 0), j_net),), no_courtyard=not j_courtyard),
            Part("U3", 2 * MM, x=dx, side=u_side, pads=(net(smd_pad("1", 0, 0), u_net),)),
        ]
    )


def test_a_plated_pad_over_a_bottom_smd_pad_of_another_net_is_a_short() -> None:
    static, placement, _ = tht_on_smd()
    (v,) = run(RULE, static, placement)[0]
    assert v.rule == "HARD-PAD-SHORT"
    assert v.refs == ("U3", "J1")  # row order: keys sort U3 first
    assert v.side == "bottom"
    assert v.nets == ("+5V", "GND")
    assert v.pins == ("J1.1", "U3.1")
    assert v.measured == 400_000 * 400_000  # the square lies inside the round pad
    # the square has to leave the round pad: its far edge from J1's centre is 0.2 mm, the pad radius 0.4 mm
    assert v.magnitude == 600_000
    assert v.extra["shorts"] == (("U3.1", "+5V", "J1.1", "GND"),)
    assert "U3.1 (+5V) touches J1.1 (GND)" in RULE.hint(v)
    assert [a.tool for a in RULE.fix_actions(v)] == ["nudge", "legalise"]


def test_the_same_short_on_the_same_side_is_reported_too() -> None:
    static, placement, _ = tht_on_smd(u_side=0, j_courtyard=False)
    (v,) = run(RULE, static, placement)[0]
    assert v.side == "top"


@pytest.mark.parametrize(
    ("j_net", "u_net"), [("GND", "GND"), (None, "+5V"), ("GND", None)], ids=["same", "j-none", "u-none"]
)
def test_same_net_and_unnetted_pads_are_not_shorts(j_net: str | None, u_net: str | None) -> None:
    static, placement, _ = tht_on_smd(j_net=j_net, u_net=u_net)
    assert run(RULE, static, placement)[0] == []


def test_smd_pads_on_opposite_sides_never_meet_and_same_side_smd_is_the_courtyard_rule() -> None:
    for side in (0, 1):
        static, placement, _ = build(
            [
                Part("A", 2 * MM, pads=(net(smd_pad("1", 0, 0), "N1"),)),
                Part("B", 2 * MM, side=side, pads=(net(smd_pad("1", 0, 0), "N2"),)),
            ]
        )
        assert run(RULE, static, placement)[0] == []


def test_a_non_plated_hole_is_not_a_short() -> None:
    hole = Pad(
        "", PadKind.NPTH, PadShape.CIRCLE, (0, 0), 0, (800_000, 800_000), ("*.Cu",), drill=(800_000, 800_000)
    )
    static, placement, _ = build(
        [
            Part("H1", 3 * MM, pads=(net(hole, "GND"),)),
            Part("U3", 2 * MM, side=1, pads=(net(smd_pad("1", 0, 0), "+5V"),)),
        ]
    )
    assert run(RULE, static, placement)[0] == []


def test_pads_of_one_part_are_never_compared() -> None:
    static, placement, _ = build(
        [Part("NT1", 3 * MM, pads=(net(tht_pad("1", 0, 0), "A"), net(smd_pad("2", 300_000, 0), "B")))]
    )
    assert run(RULE, static, placement)[0] == []


def test_fires_from_the_penetration_limit_on() -> None:
    """Two square SMD / plated pads side by side: 1 um deep fires, 1 nm less does not."""
    sq = Pad("1", PadKind.THT, PadShape.RECT, (0, 0), 0, (MM, MM), ("*.Cu",), drill=(MM // 2, MM // 2))

    def at(dx: int) -> list[Any]:
        static, placement, _ = build(
            [
                Part("J1", 3 * MM, pads=(net(sq, "A"),)),
                Part("U3", 2 * MM, x=dx, side=1, pads=(net(smd_pad("1", 0, 0, MM, MM), "B"),)),
            ]
        )
        return run(RULE, static, placement)[0]

    assert at(MM) == []  # edge to edge
    assert at(MM - 999) == []
    (v,) = at(MM - 1_000)
    assert v.magnitude == 1_000


def test_round_pads_follow_their_outline_not_their_box() -> None:
    """A plated 0.8 mm round pad and a 0.4 mm square whose corner sits in the round pad's box corner but
    outside the circle."""
    static, placement, _ = tht_on_smd(dx=500_000 + 200_000)  # square from 0.5 to 0.9 mm in x
    assert run(RULE, static, placement)[0] == []
    static, placement, _ = build(
        [
            Part("J1", 3 * MM, pads=(net(tht_pad("1", 0, 0), "GND"),)),
            Part("U3", 2 * MM, x=520_000, y=520_000, side=1, pads=(net(smd_pad("1", 0, 0), "+5V"),)),
        ]
    )
    # the square's corner (0.32, 0.32) is 0.453 mm from J1's centre: inside the box, outside the circle
    assert run(RULE, static, placement)[0] == []


def test_an_exempt_pair_is_not_reported() -> None:
    static, placement, _ = tht_on_smd()
    limit = {
        "id": "L1", "rule": "HARD-PAD-SHORT", "param": "exempt", "value": True, "on": {"pair": ["J1", "U3"]},
        "provenance": {"by": "human"}, "status": "approved",
    }  # fmt: skip
    assert run(RULE, static, placement, {"limits": [limit]})[0] == []


def test_delta_cost_and_row_findings_follow_random_moves() -> None:
    parts = [
        Part("J1", 6 * MM, pads=tuple(net(tht_pad(str(k + 1), k * 2_540_000, 0), f"J{k}") for k in range(3))),
        Part(
            "J2", 4 * MM, x=3 * MM, pads=(net(tht_pad("1", 0, 0), "J0"), net(tht_pad("2", 0, 2_540_000), "X"))
        ),
        Part(
            "U3",
            3 * MM,
            x=MM,
            side=1,
            pads=(net(smd_pad("1", 0, 0), "P"), net(smd_pad("2", 950_000, 0), "J1")),
        ),
        Part("U4", 3 * MM, x=-MM, pads=(net(smd_pad("1", 0, 0), "Q"),)),
    ]
    static, placement, _ = build(parts)
    rng = random.Random(7)
    ctx = run(RULE, static, placement)[1]
    state = RULE.prepare(static, placement, Routing(), {}, ctx)
    for _ in range(120):
        rows = tuple(sorted(rng.sample(range(len(parts)), rng.choice((1, 1, 2)))))
        mv = Move(
            rows,
            tuple(rng.randint(-4, 4) * 500_000 for _ in rows),
            tuple(rng.randint(-2, 2) * 500_000 for _ in rows),
            tuple(rng.choice((0, 90_000, 180_000, 45_000)) for _ in rows),
            tuple(rng.choice((0, 1)) for _ in rows),
        )
        before = totals(run(RULE, static, placement)[0])
        d = RULE.delta_cost(state, mv)
        placement = pose_after(placement, mv)
        after_vs = run(RULE, static, placement)[0]
        after = totals(after_vs)
        assert (d.hard_count, d.hard_magnitude) == (after[0] - before[0], after[1] - before[1])
        state = RULE.apply(state, mv)
        found = RULE.row_findings(state, placement, range(len(parts)))
        assert [(f.ids, f.magnitude) for f in found] == [(v.ids, v.magnitude) for v in after_vs]


def test_the_placer_sees_the_short_as_hard() -> None:
    """Putting J1's plated pad onto U3's pad raises the evaluator's HARD key by one."""
    static, placement, routing = tht_on_smd(dx=5 * MM)
    ev = Evaluator(static, placement, routing, load_intent(None), load_fab(None), default_ruleset())
    assert "HARD-PAD-SHORT" in ev.hard_rule_ids()
    found = HardFindings(ev)
    assert [f for f in found.findings() if f[0] == "HARD-PAD-SHORT"] == []
    j = row(static, "J1")
    onto = move_of(placement, j, 5 * MM, 0)
    count, mag = ev.hard_delta(onto)
    assert count >= 1 and mag > 0
    ev.apply(onto)
    found.check()
    assert [f[0] for f in found.findings()].count("HARD-PAD-SHORT") == 1


# --------------------------------------------------------------------------- custom pads from a file

_CUSTOM = (
    '(pad "1" smd custom (at 0 0 {angle}) (size 0.4 0.4) (layers "B.Cu" "B.Mask") (net 1 "+5V") '
    "(options (clearance outline) (anchor rect)) "
    "(primitives (gr_poly (pts (xy -0.2 0) (xy 0.2 0) (xy 0.2 3) (xy -0.2 3)) (width 0) (fill yes))) "
    '(uuid "p1"))'
)


def _board(fp_angle: int, probes: list[tuple[float, float]]) -> str:
    """U3 on the bottom at (120, 115) turned ``fp_angle``; its custom pad has a 3 mm long arm that runs to +y
    in the file's pad frame. One plated GND pad per probe point (parts P0, P1, ...)."""
    rot = f" {fp_angle}" if fp_angle else ""
    probe_fps = "".join(
        f'(footprint "T:P" (layer "F.Cu") (uuid "00000000-0000-0000-0000-00000000010{k}") (at {x} {y}) '
        f'(property "Reference" "P{k}" (at 0 0 0) (layer "F.SilkS")) '
        '(pad "1" thru_hole circle (at 0 0) (size 0.6 0.6) (drill 0.3) (layers "*.Cu" "*.Mask") '
        f'(net 2 "GND") (uuid "q{k}")))'
        for k, (x, y) in enumerate(probes)
    )
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness 1.6)) (paper "A4")\n'
        '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n\t(setup)\n'
        '\t(net 0 "") (net 1 "+5V") (net 2 "GND")\n'
        "\t(gr_rect (start 100 100) (end 140 130) (stroke (width 0.1) (type default)) (fill no) "
        '(layer "Edge.Cuts") (uuid "r1"))\n'
        f'\t(footprint "T:U" (layer "B.Cu") (uuid "00000000-0000-0000-0000-000000000001") (at 120 115{rot}) '
        '(property "Reference" "U3" (at 0 0 0) (layer "B.SilkS")) (attr smd) '
        f"{_CUSTOM.format(angle=fp_angle)})\n\t{probe_fps}\n)\n"
    )


@pytest.mark.parametrize(
    ("angle", "hit", "miss"),
    [(0, (120, 117.5), (120, 112.5)), (90, (122.5, 115), (117.5, 115))],
    ids=["0", "90"],
)
def test_a_custom_pad_arm_on_a_bottom_part_lies_where_kicad_draws_it(
    angle: int, hit: tuple[float, float], miss: tuple[float, float]
) -> None:
    """A flipped pad's primitives are mirrored in the file like its position: on the board the arm runs
    along the file's direction turned by the pad angle."""
    read = parse_board(_board(angle, [hit, miss]))
    vs = run(RULE, read.static, read.placement)[0]
    assert [sorted(v.refs) for v in vs] == [["P0", "U3"]]
    assert vs[0].side == "bottom"
