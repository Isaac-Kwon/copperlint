"""CURRENT-WIDTH: formula goldens, exact limits, widest-path and coarse modes, invariances, smoke."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from routed_support import BoardSpec, PadSpec, PartSpec, moved, nm, prepared, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing, Track
from copperlint.rules.builtin._ipc_width import Ipc2152Table, dec, ipc2221_width_nm
from copperlint.rules.builtin.current_width import CurrentWidth
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = CurrentWidth()
ROOT = Path(__file__).resolve().parents[4]
MM = 1_000_000
K_EXT, K_INT = dec(0.048), dec(0.024)
T35 = 35_000


def req(current: float, thickness: int = T35, k: Decimal = K_EXT, dt: float = 10.0) -> int:
    return ipc2221_width_nm(dec(current), dec(dt), thickness, k)


# --------------------------------------------------------------------------- formula


def test_ipc2221_golden_value() -> None:
    # A = (1 / (0.048 * 10**0.44)) ** (1 / 0.725) = 16.2960013472... mil2; / 1.378 mil copper = 300386.52 um
    assert req(1.0) == 300_387
    assert req(0.0) == 0


def test_internal_layers_need_the_area_ratio() -> None:
    ratio = Decimal(2) ** (1 / Decimal("0.725"))
    assert abs(Decimal(req(1.0, k=K_INT)) - Decimal(req(1.0)) * ratio) <= 2


def test_thickness_and_current_scaling_are_exact_up_to_rounding() -> None:
    assert abs(2 * req(1.0, 2 * T35) - req(1.0)) <= 2
    scale = Decimal(2) ** Decimal("0.725")
    assert abs(ipc2221_width_nm(dec(1) * scale, dec(10), T35, K_EXT) - 2 * req(1.0)) <= 2


def test_ipc2152_table_interpolates_only_inside_its_curves() -> None:
    table = Ipc2152Table()
    assert table.width_nm(dec(1), dec(10), T35) is None
    table.add_curve(10, T35, [(1, 300_000), (4, 1_200_000)])
    assert table.width_nm(dec(1), dec(10), T35) == 300_000
    assert table.width_nm(dec(2), dec(10), T35) == 600_000  # linear in log-log: width proportional to current
    assert table.width_nm(dec(5), dec(10), T35) is None
    assert table.width_nm(dec(2), dec(20), T35) is None
    with pytest.raises(ValueError, match="two points"):
        table.add_curve(10, T35, [(1, 1)])


# --------------------------------------------------------------------------- boards


def hdr(current: float = 3.0, a: str = "J1.1", b: str = "R1.1", eid: str = "cp1") -> dict[str, Any]:
    return {"current_paths": [{"id": eid, "status": "approved", "from": a, "to": b, "current_a": current}]}


def two_ends(**kw: Any) -> BoardSpec:
    parts = [
        PartSpec("J1", [PadSpec("1", (0.0, 0.0), "VBAT", size=(1.0, 1.0))], at=(5.0, 5.0)),
        PartSpec("R1", [PadSpec("1", (0.0, 0.0), "VBAT", size=(1.0, 1.0))], at=(30.0, 5.0)),
    ]
    return BoardSpec(parts=parts, core_mm=0.2, **kw)


def tk(x0: float, x1: float, w: int, y: float = 5.0, layer: str = "F.Cu", net: str = "VBAT") -> Track:
    return Track((nm(x0), nm(y)), (nm(x1), nm(y)), w, layer, net)


def check(spec: BoardSpec, intent: dict[str, Any], **kw: Any) -> list[Any]:
    return run(RULE, spec, intent=intent, **kw)[0]


def test_limit_is_strict_at_one_nm() -> None:
    need = req(3.0)
    assert need > 0
    assert check(two_ends(tracks=[tk(5, 30, need)]), hdr()) == []
    (v,) = check(two_ends(tracks=[tk(5, 30, need - 1)]), hdr())
    assert (v.measured, v.limit, v.unit, v.side, v.nets) == (need - 1, need, "mm", "top", ("VBAT",))
    assert v.cost == pytest.approx(1 / need)
    assert v.pins == ("J1.1", "R1.1") and v.refs == ("J1", "R1")
    assert v.extra["current_a"] == 3.0 and v.extra["layer"] == "F.Cu"


def test_hint_and_fix() -> None:
    (v,) = check(two_ends(tracks=[tk(5, 30, nm(0.25))]), hdr())
    text = RULE.hint(v)
    assert text.startswith("VBAT carries 3 A (intent): track on F.Cu") and "IPC-2221 needs" in text
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "widen_track" and fix.args["net"] == "VBAT"
    assert fix.args["width_mm"] == pytest.approx(req(3.0) / MM)


def test_widest_route_is_judged() -> None:
    need = req(3.0)
    # two routes: straight narrow, detour wide
    detour = [
        Track((nm(5), nm(5)), (nm(5), nm(10)), 2 * need, "F.Cu", "VBAT"),
        Track((nm(5), nm(10)), (nm(30), nm(10)), 2 * need, "F.Cu", "VBAT"),
        Track((nm(30), nm(10)), (nm(30), nm(5)), 2 * need, "F.Cu", "VBAT"),
    ]
    both = two_ends(tracks=[tk(5, 30, nm(0.1)), *detour])
    assert check(both, hdr()) == []
    only_narrow = two_ends(tracks=[tk(5, 30, nm(0.1))])
    assert len(check(only_narrow, hdr())) == 1


def test_adjacent_narrow_pieces_merge_and_separate_runs_do_not() -> None:
    need = req(3.0)
    pieces = [
        tk(5, 10, need - 10),
        tk(10, 15, need - 100),
        tk(15, 20, need + 10),
        tk(20, 25, need - 5),
        tk(25, 30, need),
    ]
    vs = check(two_ends(tracks=pieces), hdr())
    assert sorted((v.measured, v.limit) for v in vs) == [(need - 100, need), (need - 5, need)]
    assert len(vs) == 2


def test_split_track_and_translation_change_nothing() -> None:
    need = req(3.0)
    one = check(two_ends(tracks=[tk(5, 30, need - 7)]), hdr())
    two = check(two_ends(tracks=[tk(5, 17, need - 7), tk(17, 30, need - 7)]), hdr())
    assert [(v.measured, v.limit, v.cost) for v in one] == [(v.measured, v.limit, v.cost) for v in two]
    spec = two_ends(tracks=[tk(5, 30, need - 7)])
    static, pl, routing = spec.build()
    dx, dy = 1_234_567, -7_654_321
    pl2 = Placement(pl.x + dx, pl.y + dy, pl.rot, pl.side, pl.locked, pl.outline)
    routing2 = Routing(
        tuple(
            Track((t.start[0] + dx, t.start[1] + dy), (t.end[0] + dx, t.end[1] + dy), t.width, t.layer, t.net)
            for t in routing.tracks
        )
    )
    moved_vs = run(RULE, (static, pl2, routing2), intent=hdr())[0]
    assert [(v.measured, v.limit) for v in moved_vs] == [(v.measured, v.limit) for v in one]


def test_currents_of_paths_sharing_copper_add() -> None:
    parts = [
        PartSpec("J1", [PadSpec("1", (0.0, 0.0), "N", size=(1.0, 1.0))], at=(5.0, 5.0)),
        PartSpec("R1", [PadSpec("1", (0.0, 0.0), "N", size=(1.0, 1.0))], at=(30.0, 5.0)),
        PartSpec("R2", [PadSpec("1", (0.0, 0.0), "N", size=(1.0, 1.0))], at=(30.0, 10.0)),
    ]
    tracks = [
        tk(5, 30, req(1.5) + 5, net="N"),
        Track((nm(30), nm(5)), (nm(30), nm(10)), 3 * req(2.0), "F.Cu", "N"),
    ]
    spec = BoardSpec(parts=parts, tracks=tracks, core_mm=0.2)
    intent = {
        "current_paths": [
            {"id": "a", "status": "approved", "from": "J1.1", "to": "R1.1", "current_a": 1.0},
            {"id": "b", "status": "approved", "from": "J1.1", "to": "R2.1", "current_a": 0.5},
        ]
    }
    assert check(spec, intent) == []  # the trunk carries 1.5 A and is wide enough for it
    intent["current_paths"][1]["current_a"] = 1.0  # type: ignore[index]
    (v,) = check(spec, intent)  # 2.0 A on the trunk now
    assert v.limit == req(2.0) and v.extra["current_a"] == 2.0


def test_not_applicable_without_a_current_and_proposed_entries_are_ignored() -> None:
    spec = two_ends(tracks=[tk(5, 30, nm(0.1))])
    vs, ctx = run(RULE, spec, intent={})
    assert vs == [] and ctx.not_applicable_reason is not None
    proposed = {
        "current_paths": [{"id": "x", "status": "proposed", "from": "J1.1", "to": "R1.1", "current_a": 9}]
    }
    vs, ctx = run(RULE, spec, intent=proposed)
    assert vs == [] and ctx.not_applicable_reason is not None
    zero = hdr(0.0)
    assert run(RULE, spec, intent=zero)[1].not_applicable_reason is not None


def test_not_applicable_in_the_engine_without_tracks() -> None:
    static, pl, routing = two_ends().build()
    body = lint_body(static, pl, routing, hdr(), {}, RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0"))
    assert body["ruleset"]["rules"]["CURRENT-WIDTH"]["status"] == "not_applicable"


def test_unrouted_ends_and_unresolved_pins_are_unknown() -> None:
    spec = two_ends(tracks=[tk(5, 10, nm(0.1))])
    vs, ctx = run(RULE, spec, intent=hdr())
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["CURRENT-WIDTH:unrouted"]
    vs, ctx = run(RULE, spec, intent=hdr(a="Z9.1"))
    assert vs == [] and "CURRENT-WIDTH:pin_unresolved" in {u.kind for u in ctx.unknowns}


def test_default_copper_thickness_is_reported() -> None:
    spec = BoardSpec(parts=two_ends().parts, tracks=[tk(5, 30, nm(0.1))])  # no stack-up thickness
    vs, ctx = run(RULE, spec, intent=hdr())
    assert len(vs) == 1 and "CURRENT-WIDTH:copper_thickness_default" in {u.kind for u in ctx.unknowns}


def test_inner_layers_use_the_internal_constant() -> None:
    four = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    through = Track((nm(5), nm(5)), (nm(30), nm(5)), 1, "In1.Cu", "VBAT")
    parts = [
        PartSpec(
            "J1",
            [PadSpec("1", (0.0, 0.0), "VBAT", kind=PadKind.THT, drill=0.5, size=(1.0, 1.0))],
            at=(5.0, 5.0),
        ),
        PartSpec(
            "R1",
            [PadSpec("1", (0.0, 0.0), "VBAT", kind=PadKind.THT, drill=0.5, size=(1.0, 1.0))],
            at=(30.0, 5.0),
        ),
    ]
    inner = req(3.0, k=K_INT)
    ext = req(3.0)
    assert inner > ext
    ok = BoardSpec(
        parts=parts,
        copper=four,
        core_mm=0.2,
        tracks=[Track(through.start, through.end, inner, "In1.Cu", "VBAT")],
    )
    assert check(ok, hdr()) == []
    (v,) = check(
        BoardSpec(
            parts=parts,
            copper=four,
            core_mm=0.2,
            tracks=[Track(through.start, through.end, inner - 1, "In1.Cu", "VBAT")],
        ),
        hdr(),
    )
    assert v.side is None and v.extra["layer"] == "In1.Cu"
    mid = BoardSpec(
        parts=parts,
        copper=four,
        core_mm=0.2,
        tracks=[Track(through.start, through.end, ext, "In1.Cu", "VBAT")],
    )
    assert len(check(mid, hdr())) == 1
    assert check(mid, hdr(), params={"internal_as_external": True}) == []


def test_parameters_delta_t_and_model() -> None:
    spec = two_ends(tracks=[tk(5, 30, req(3.0))])
    assert check(spec, hdr()) == []
    assert len(check(spec, hdr(), params={"delta_t_c": 5.0})) == 1  # a smaller rise needs more copper
    # ipc2152_table model with the default (empty) table: nothing is checked, and it says so
    vs, ctx = run(RULE, spec, intent=hdr(), params={"model": "ipc2152_table"})
    assert vs == [] and "CURRENT-WIDTH:ipc2152_table_missing" in {u.kind for u in ctx.unknowns}
    table = Ipc2152Table()
    table.add_curve(10, T35, [(1, 300_000), (6, 1_800_000)])

    class WithTable(CurrentWidth):
        pass

    WithTable.table = table
    rule = WithTable()
    vs, _ = run(rule, spec, intent=hdr(5.0), params={"model": "ipc2152_table"})
    assert [(v.limit, v.extra["model"]) for v in vs] == [(1_500_000, "ipc2152_table")]


def facts_of(static: BoardStatic, roles: dict[str, str]) -> dict[str, Any]:
    comps = [{"id": fp.key, "ref": fp.ref, "role": roles.get(fp.ref, "passive")} for fp in static.footprints]
    return {"schema": "copperlint/facts@0", "components": comps, "nets": []}


def coarse(max_a: float = 3.0) -> dict[str, Any]:
    return {"net_classes": [{"id": "nc", "status": "approved", "nets": ["P"], "max_current_a": max_a}]}


def rail_board(rail_w: int, branch_w: int) -> BoardSpec:
    parts = [
        PartSpec("J1", [PadSpec("1", (0.0, 0.0), "P", size=(1.0, 1.0))], at=(5.0, 5.0)),
        PartSpec("L1", [PadSpec("1", (0.0, 0.0), "P", size=(1.0, 1.0))], at=(30.0, 5.0)),
        PartSpec("C1", [PadSpec("1", (0.0, 0.0), "P", size=(0.5, 0.5))], at=(17.0, 9.0)),
    ]
    tracks = [tk(5, 30, rail_w, net="P"), Track((nm(17), nm(5)), (nm(17), nm(9)), branch_w, "F.Cu", "P")]
    return BoardSpec(parts=parts, tracks=tracks, core_mm=0.2)


def test_coarse_mode_checks_terminal_routes_not_decap_branches() -> None:
    need = req(3.0)
    spec = rail_board(need, nm(0.05))
    static, pl, routing = spec.build()
    facts = facts_of(static, {"J1": "connector", "L1": "inductor", "C1": "passive"})
    assert run(RULE, (static, pl, routing), intent=coarse(), facts=facts)[0] == []
    thin_rail = rail_board(need - 1, nm(0.05))
    static, pl, routing = thin_rail.build()
    (v,) = run(RULE, (static, pl, routing), intent=coarse(), facts=facts)[0]
    assert v.measured == need - 1 and v.extra["source"] == "max_current_a"
    # with C1 a terminal as well (role connector), its stub is a route of its own and fires
    facts2 = facts_of(static, {"J1": "connector", "L1": "inductor", "C1": "connector"})
    assert len(run(RULE, (static, pl, routing), intent=coarse(), facts=facts2)[0]) == 2


def test_coarse_mode_with_fewer_than_two_terminals_is_unknown() -> None:
    static, pl, routing = rail_board(req(3.0), nm(0.05)).build()
    vs, ctx = run(RULE, (static, pl, routing), intent=coarse(), facts=facts_of(static, {}))
    assert vs == [] and "CURRENT-WIDTH:terminals" in {u.kind for u in ctx.unknowns}
    assert ctx.not_applicable_reason is not None  # no source could be built


def test_loads_use_the_route_from_the_source() -> None:
    static, pl, routing = rail_board(req(0.25) - 1, nm(0.02)).build()
    intent = {
        "net_classes": [
            {
                "id": "nc",
                "status": "approved",
                "nets": ["P"],
                "source": "J1.1",
                "loads": [{"pin": "L1.1", "current_a": 0.1}, {"pin": "C1.1", "current_a": 0.15}],
            }
        ]
    }
    vs, _ = run(RULE, (static, pl, routing), intent=intent)
    # 0.25 A on the rail up to the branch point, 0.1 A beyond it, 0.15 A on the branch. The rail piece and
    # the branch are one run along the route to the capacitor; the worst of them (the branch) is reported
    assert [(v.measured, v.limit, v.extra["items"]) for v in vs] == [
        (nm(0.02), req(0.15), ("track#0", "track#1"))
    ]
    assert {v.extra["source"] for v in vs} == {"loads"}


def test_perturbation_narrowing_one_segment_adds_one() -> None:
    need = req(3.0)
    base = [tk(5, 15, need), tk(15, 25, need), tk(25, 30, need)]
    assert check(two_ends(tracks=base), hdr()) == []
    base[1] = tk(15, 25, nm(0.1))
    (v,) = check(two_ends(tracks=base), hdr())
    assert v.measured == nm(0.1)


def test_instance_counts_and_placement_moves_change_nothing() -> None:
    spec = two_ends(tracks=[tk(5, 30, nm(0.1))])
    triple = spec.build()
    static, pl, routing = triple
    vs, ctx = run(RULE, triple, intent=hdr())
    assert RULE.instance_counts(static, pl, routing, hdr(), ctx, vs) == (1, 1)
    state = prepared(RULE, triple, intent=hdr())
    d = RULE.delta_cost(state, moved(pl, 0, x=int(pl.x[0]) + 3 * MM))
    assert (d.hard_count, d.hard_magnitude, d.soft) == (0, 0, 0.0)
    assert RULE.apply(state, moved(pl, 0)) is state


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
    assert a["body"]["ruleset"]["rules"]["CURRENT-WIDTH"]["status"] == "not_applicable"
