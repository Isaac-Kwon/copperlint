"""VIA-IN-PAD: exact cases, policy and exemptions, pad moves against fixed vias, smoke on committed boards."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from routed_support import BoardSpec, PadSpec, PartSpec, moved, nm, prepared, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic, Placement, Routing, Via, ViaKind
from copperlint.rules.base import Move
from copperlint.rules.builtin.via_in_pad import ViaInPad
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = ViaInPad()
ROOT = Path(__file__).resolve().parents[4]
MM = 1_000_000
FORBID = {"via_in_pad": {"policy": "forbidden"}}


def cap(
    at: tuple[float, float] = (10.0, 10.0), net: str = "N", bottom: bool = False, **kw: object
) -> PartSpec:
    return PartSpec(
        "C1",
        [PadSpec("1", (0.0, 0.0), net, size=(1.0, 1.0)), PadSpec("2", (3.0, 0.0), "M", size=(1.0, 1.0))],
        at=at,
        bottom=bottom,
        **kw,  # type: ignore[arg-type]
    )


def raw_via(x: int, y: int, net: str | None = "N", **kw: object) -> Via:
    fields: dict[str, object] = {
        "at": (x, y),
        "size": 600_000,
        "drill": 300_000,
        "layers": ("F.Cu", "B.Cu"),
        "net": net,
    }
    fields.update(kw)
    return Via(**fields)  # type: ignore[arg-type]


def board(*vias: Via, part: PartSpec | None = None, **kw: object) -> BoardSpec:
    return BoardSpec(parts=[part or cap()], vias=list(vias), **kw)  # type: ignore[arg-type]


# pad 1 spans x 9.5..10.5, y 9.5..10.5; drill radius 0.15 mm
EDGE = 10 * MM + 500_000


@pytest.mark.parametrize(
    ("dx", "mag"),
    [(150_000 + 1, None), (150_000, None), (150_000 - 1, 1), (150_000 - 50_000, 50_000), (0, 150_000)],
)
def test_tangent_and_just_inside_on_the_right_edge(dx: int, mag: int | None) -> None:
    vs, _ = run(RULE, board(raw_via(EDGE + dx, 10 * MM)), fab=FORBID)
    if mag is None:
        assert vs == []
        return
    (v,) = vs
    assert (v.measured, v.limit, v.magnitude, v.unit, v.side) == (mag, 0, mag, "mm", "top")
    assert v.at == (EDGE + dx, 10 * MM)
    assert v.discriminator.startswith("via:via#0|pad:")
    assert v.pins == ("C1.1",) and v.nets == ("N",)


def test_centre_in_the_pad_has_full_penetration() -> None:
    (v,), _ = run(RULE, board(raw_via(10 * MM, 10 * MM)), fab=FORBID)
    assert v.magnitude == 650_000  # 0.15 hole radius + 0.50 to the nearest edge


def test_corner_distance_is_euclidean() -> None:
    # corner (10.5, 10.5); centre 0.1 mm right and 0.1 mm above it: distance 0.1414 mm < 0.15
    (v,), _ = run(RULE, board(raw_via(EDGE + 100_000, EDGE + 100_000)), fab=FORBID)
    assert v.magnitude == 150_000 - 141_421


def test_default_policy_is_forbidden_without_fab_value() -> None:
    assert len(run(RULE, board(raw_via(10 * MM, 10 * MM)))[0]) == 1


def test_policy_allowed_and_parameter_override() -> None:
    spec = board(raw_via(10 * MM, 10 * MM))
    assert run(RULE, spec, fab={"via_in_pad": {"policy": "allowed"}})[0] == []
    assert run(RULE, spec, fab=FORBID, params={"policy": "allowed"})[0] == []
    assert (
        len(run(RULE, spec, fab={"via_in_pad": {"policy": "allowed"}}, params={"policy": "forbidden"})[0])
        == 1
    )


def test_filled_capped_only_needs_both() -> None:
    fab = {"via_in_pad": {"policy": "filled_capped_only"}}
    both = board(raw_via(10 * MM, 10 * MM, filling=True, capping=True))
    fill_only = board(raw_via(10 * MM, 10 * MM, filling=True, capping=False))
    assert run(RULE, both, fab=fab)[0] == []
    (v,), _ = run(RULE, fill_only, fab=fab)
    assert "filled and capped" in RULE.hint(v)
    vs, ctx = run(RULE, board(raw_via(10 * MM, 10 * MM)), fab=fab)
    assert len(vs) == 1
    assert [u.kind for u in ctx.unknowns] == ["VIA-IN-PAD:via_protection_unknown"]
    # under 'forbidden' a filled and capped via still counts
    assert len(run(RULE, both, fab=FORBID)[0]) == 1


def test_microvia_and_span() -> None:
    four = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    micro = raw_via(10 * MM, 10 * MM, kind=ViaKind.MICRO, layers=("F.Cu", "In1.Cu"))
    assert run(RULE, board(micro, copper=four), fab=FORBID)[0] == []
    assert len(run(RULE, board(micro, copper=four), fab=FORBID, params={"allow_microvia": False})[0]) == 1
    blind = raw_via(10 * MM, 10 * MM, kind=ViaKind.BLIND_BURIED, layers=("In1.Cu", "B.Cu"))
    assert run(RULE, board(blind, copper=four), fab=FORBID)[0] == []  # not in span of the F.Cu pad
    bottom = board(blind, part=cap(bottom=True), copper=four)
    (v,), _ = run(RULE, bottom, fab=FORBID)  # the pad is on B.Cu, in the span
    assert v.side == "bottom"
    short = raw_via(10 * MM, 10 * MM, layers=("F.Cu", "In1.Cu"))
    assert run(RULE, board(short, part=cap(bottom=True), copper=four), fab=FORBID)[0] == []


def qfn() -> PartSpec:
    pads = [PadSpec(str(i + 1), (-2.0 + i * 0.5, 2.0), "S", size=(0.3, 0.8)) for i in range(8)]
    pads.append(PadSpec("9", (0.0, 0.0), "GND", size=(3.0, 3.0)))
    return PartSpec("U1", pads, at=(20.0, 20.0))


def test_exposed_pad_exemption() -> None:
    grid = [(x, y) for x in (-1.0, 0.0, 1.0) for y in (-1.0, 0.0, 1.0)]
    vias = [raw_via(20 * MM + nm(dx), 20 * MM + nm(dy), "GND") for dx, dy in grid]
    spec = BoardSpec(parts=[qfn()], vias=vias)
    assert run(RULE, spec, fab=FORBID)[0] == []
    vs, _ = run(RULE, spec, fab=FORBID, params={"exempt_thermal_pads": False})
    assert len(vs) == 9


def test_signal_pad_beside_an_exposed_pad_is_not_exempt() -> None:
    spec = BoardSpec(parts=[qfn()], vias=[raw_via(20 * MM - 2 * MM, 22 * MM, "S")])
    (v,), _ = run(RULE, spec, fab=FORBID)
    assert v.pins == ("U1.1",)


def test_exposed_pad_by_number_and_pin_function() -> None:
    small = [PadSpec(str(i + 1), (float(i), 0.0), "S", size=(0.6, 0.6)) for i in range(3)]
    ep = PadSpec("4", (1.0, 1.0), "GND", size=(0.6, 0.6))
    spec = BoardSpec(
        parts=[PartSpec("U1", [*small, ep], at=(5.0, 5.0))], vias=[raw_via(6 * MM, 6 * MM, "GND")]
    )
    assert len(run(RULE, spec, fab=FORBID)[0]) == 1  # number 4 = 3 + 1 but no pin function
    static, pl, routing = spec.build()
    fp = static.footprints[0]
    pads = tuple(replace(p, pinfunction="EP") if p.number == "4" else p for p in fp.pads)
    static2 = replace(static, footprints=(replace(fp, pads=pads),))
    assert run(RULE, (static2, pl, routing), fab=FORBID)[0] == []
    pads = tuple(replace(p, number="EP") if p.number == "4" else p for p in fp.pads)
    static3 = replace(static, footprints=(replace(fp, pads=pads),))
    assert run(RULE, (static3, pl, routing), fab=FORBID)[0] == []


def test_net_mismatch_is_unknown_not_a_violation() -> None:
    vs, ctx = run(RULE, board(raw_via(10 * MM, 10 * MM, net="OTHER")), fab=FORBID)
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["VIA-IN-PAD:net_mismatch"]


def test_through_hole_pad_is_not_checked() -> None:
    from copperlint.core.model import PadKind

    part = PartSpec(
        "J1", [PadSpec("1", (0.0, 0.0), "N", size=(2.0, 2.0), kind=PadKind.THT, drill=1.0)], at=(10.0, 10.0)
    )
    assert run(RULE, board(raw_via(10 * MM, 10 * MM), part=part), fab=FORBID)[0] == []


def test_rotated_pad_uses_its_outline() -> None:
    part = PartSpec(
        "R1", [PadSpec("1", (0.0, 0.0), "N", size=(2.0, 0.4))], at=(10.0, 10.0), rot_deg=90
    )  # the pad now spans y 9..11, x 9.8..10.2
    assert len(run(RULE, board(raw_via(10 * MM, 10 * MM + 800_000), part=part), fab=FORBID)[0]) == 1
    assert run(RULE, board(raw_via(10 * MM + 600_000, 10 * MM), part=part), fab=FORBID)[0] == []


def test_hint_and_fix_leave_the_pad() -> None:
    (v,), _ = run(RULE, board(raw_via(EDGE - 50_000, 10 * MM)), fab=FORBID)
    assert "forbids via-in-pad" in RULE.hint(v)
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "move_via" and fix.args["uuid"] == "via#0"
    x = float(fix.args["x_mm"])
    assert x == pytest.approx(10.65, abs=1e-6) and fix.args["y_mm"] == 10.0


def test_instance_counts() -> None:
    spec = board(raw_via(10 * MM, 10 * MM), raw_via(30 * MM, 30 * MM, kind=ViaKind.MICRO))
    static, pl, routing = spec.build()
    vs, ctx = run(RULE, (static, pl, routing), fab=FORBID)
    assert RULE.instance_counts(static, pl, routing, {}, ctx, vs) == (1, 1)


def test_not_applicable_without_vias() -> None:
    static, pl, routing = BoardSpec(parts=[cap()]).build()
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    body = lint_body(static, pl, routing, {}, {}, ruleset)
    assert body["ruleset"]["rules"]["VIA-IN-PAD"]["status"] == "not_applicable"


# --------------------------------------------------------------------------- invariance


def test_translation_and_rotation_invariance() -> None:
    spec = board(raw_via(EDGE - 70_000, 10 * MM + 5_000), raw_via(10 * MM, 10 * MM))
    static, pl, routing = spec.build()
    base = run(RULE, (static, pl, routing), fab=FORBID)[0]
    dx, dy = 1_234_567, -7_654_321
    shifted_pl = Placement(pl.x + dx, pl.y + dy, pl.rot, pl.side, pl.locked, pl.outline)
    shifted_routing = Routing(vias=tuple(replace(v, at=(v.at[0] + dx, v.at[1] + dy)) for v in routing.vias))
    other = run(RULE, (static, shifted_pl, shifted_routing), fab=FORBID)[0]
    assert [(v.ids, v.measured, v.magnitude, v.discriminator) for v in base] == [
        (v.ids, v.measured, v.magnitude, v.discriminator) for v in other
    ]


def test_uninvolved_part_changes_nothing() -> None:
    a = board(raw_via(EDGE - 70_000, 10 * MM))
    b = BoardSpec(
        parts=[cap(), PartSpec("R9", [PadSpec("1", (0.0, 0.0), "Z")], at=(50.0, 50.0))],
        vias=a.vias,
    )
    va, vb = run(RULE, a, fab=FORBID)[0], run(RULE, b, fab=FORBID)[0]
    assert [(v.measured, v.discriminator) for v in va] == [(v.measured, v.discriminator) for v in vb]


def test_perturbation_adds_one_via_in_pad() -> None:
    base = board(raw_via(10 * MM + 2 * MM, 10 * MM + 2 * MM))
    assert run(RULE, base, fab=FORBID)[0] == []
    worse = board(raw_via(10 * MM + 2 * MM, 10 * MM + 2 * MM), raw_via(10 * MM, 10 * MM))
    assert len(run(RULE, worse, fab=FORBID)[0]) == 1


# --------------------------------------------------------------------------- delta == full


def scene() -> tuple[BoardStatic, Placement, Routing]:
    parts = [
        cap(),
        PartSpec(
            "C2",
            [PadSpec("1", (0.0, 0.0), "N", size=(1.0, 0.8)), PadSpec("2", (2.0, 0.0), "N")],
            at=(20.0, 10.0),
        ),
        PartSpec("C3", [PadSpec("1", (0.0, 0.0), "N", size=(0.6, 0.6))], at=(15.0, 15.0), bottom=True),
    ]
    vias = [
        raw_via(10 * MM, 10 * MM),
        raw_via(20 * MM + 400_000, 10 * MM),
        raw_via(15 * MM, 15 * MM),
        raw_via(13 * MM, 10 * MM),
        raw_via(18 * MM, 12 * MM, net=None),
        raw_via(22 * MM, 10 * MM, kind=ViaKind.MICRO),
    ]
    return BoardSpec(parts=parts, vias=vias).build()


MOVE = st.tuples(
    st.integers(0, 2),
    st.integers(-6, 6),
    st.integers(-6, 6),
    st.sampled_from([0, 90_000, 45_000]),
    st.sampled_from([0, 1]),
    st.booleans(),
)


def pose_after(pl: Placement, mv: Move) -> Placement:
    for k, r in enumerate(mv.rows):
        pl = pl.with_pose(r, x=mv.x[k], y=mv.y[k], rot=mv.rot[k], side=mv.side[k])  # type: ignore[arg-type]
    return pl


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_evaluation_equals_sum_of_deltas(moves: list[tuple[int, int, int, int, int, bool]]) -> None:
    static, pl, routing = scene()
    state = prepared(RULE, (static, pl, routing), fab=FORBID)
    cur = (len(vs := run(RULE, (static, pl, routing), fab=FORBID)[0]), sum(v.magnitude or 0 for v in vs))
    for row, ox, oy, rot, side, swap in moves:
        if swap and row != 0:
            mv = Move(
                (0, row),
                (int(pl.x[row]), int(pl.x[0])),
                (int(pl.y[row]), int(pl.y[0])),
                (int(pl.rot[0]), int(pl.rot[row])),
                (int(pl.side[0]), int(pl.side[row])),
            )
        else:
            mv = moved(
                pl, row, x=int(pl.x[row]) + ox * 300_000, y=int(pl.y[row]) + oy * 300_000, rot=rot, side=side
            )
        d = RULE.delta_cost(state, mv)
        state = RULE.apply(state, mv)
        pl = pose_after(pl, mv)
        vs = run(RULE, (static, pl, routing), fab=FORBID)[0]
        new = (len(vs), sum(v.magnitude or 0 for v in vs))
        assert (new[0] - cur[0], new[1] - cur[1]) == (d.hard_count, d.hard_magnitude)
        assert d.soft == 0.0
        cur = new


def test_a_pad_moved_onto_a_via_costs_its_magnitude() -> None:
    static, pl, routing = board(raw_via(30 * MM, 10 * MM)).build()
    state = prepared(RULE, (static, pl, routing), fab=FORBID)
    d = RULE.delta_cost(state, moved(pl, 0, x=30 * MM))
    assert (d.hard_count, d.hard_magnitude) == (1, 650_000)
    assert RULE.delta_cost(state, moved(pl, 0)).hard_count == 0


# --------------------------------------------------------------------------- committed boards

BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_committed_boards_smoke_and_determinism(name: str) -> None:
    from copperlint.pipeline import lint_board

    path = ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb"
    a = lint_board(path, generated_at="2026-01-01T00:00:00Z").report
    b = lint_board(path, generated_at="2026-01-01T00:00:00Z").report
    assert a == b
    assert a["body"]["ruleset"]["rules"]["VIA-IN-PAD"]["status"] in ("ran", "not_applicable")


def test_policy_is_recorded_as_an_applied_fab_value() -> None:
    spec = board(raw_via(10 * MM, 10 * MM))
    _, ctx = run(RULE, spec, fab={"via_in_pad": {"policy": "filled_capped_only"}, "name": "p@1"})
    got = ctx.fab_applied["via_in_pad_policy"]
    assert (got["value"], got["unit"], got["level"], got["profile"]) == (
        "filled_capped_only",
        "none",
        "preferred",
        "p@1",
    )
    _, ctx = run(RULE, spec)
    assert ctx.fab_applied["via_in_pad_policy"]["value"] == "forbidden"
    assert ctx.fab_applied["via_in_pad_policy"]["level"] == "rule_default"
    _, ctx = run(RULE, spec, fab=FORBID, params={"policy": "allowed"})
    assert "via_in_pad_policy" not in ctx.fab_applied
