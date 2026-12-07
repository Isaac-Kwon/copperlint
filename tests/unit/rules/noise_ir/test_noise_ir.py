"""NOISE-IR: hand-checked resistances, current sharing, return path, units and metamorphic checks."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from perturb import check_invariants
from perturb import run as perturb_run
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, trk, via, zone
from soft_board_builder import simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.io.kicad_file.reader import load_board
from copperlint.pipeline import lint_board, lint_model
from copperlint.rules.base import Move, RuleContext, Violation
from copperlint.rules.builtin.noise_ir import NoiseIr, _spread_exact
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog
from copperlint.rules.report import convert_measure

RULE = NoiseIr()
ROOT = Path(__file__).resolve().parents[4]
RHO = Decimal("1.7241e-8")
THICK = Decimal("35e-6")


def r_track_nohm(length_mm: float, width_mm: float = 1.0) -> int:
    """Hand formula in SI: rho * l / (w * t), as an integer nano-ohm (half-even)."""
    ohm = RHO * Decimal(str(length_mm)) / 1000 / (Decimal(str(width_mm)) / 1000 * THICK)
    return int((ohm * 10**9).quantize(Decimal(1)))


def facts_for(spec: BoardSpec, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    static, _, _ = spec.build()
    comps = {fp.key: {"role": "ic"} for fp in static.footprints if fp.ref.startswith("U")}
    facts = simple_facts(static, comps)
    facts.update(extra or {})
    return facts


def lint(
    spec: BoardSpec, intent: Mapping[str, Any], params: Mapping[str, Any] | None = None
) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=facts_for(spec), params=dict(params or {}))
    vs = RULE.violations(static, pl, routing, intent, ctx)
    return vs, ctx


def klass(**kw: Any) -> dict[str, Any]:
    entry = {"id": "ir1", "status": "approved", "nets": ["VOUT"], "kind": "power", **kw}
    return {"net_classes": [entry]}


def one_track(length_mm: float = 100.0, width_mm: float = 1.0, **kw: Any) -> BoardSpec:
    return BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "VOUT", pintype="power_out")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "VOUT", pintype="power_in")], at=(length_mm, 0)),
        ],
        tracks=[trk(0, 0, length_mm, 0, w=width_mm, net="VOUT")],
        core_mm=None,
        **kw,
    )


def test_registered_and_not_applicable_without_a_budget() -> None:
    assert "NOISE-IR" in REGISTRY
    assert RULE.needs == {"tracks"}
    vs, ctx = lint(one_track(), {})
    assert vs == [] and ctx.not_applicable_reason is not None
    proposed = klass(max_ir_drop_mv=1, max_current_a=1)
    proposed["net_classes"][0]["status"] = "proposed"
    assert lint(one_track(), proposed)[1].not_applicable_reason is not None


def test_track_resistance_hand_value_to_a_microvolt() -> None:
    # 100 mm x 1 mm x 35 um at 20 C: 49.26 mohm, 1 A -> 49.26 mV
    assert r_track_nohm(100) == 49_260_000
    vs, ctx = lint(one_track(), klass(max_ir_drop_mv=40, max_current_a=1))
    assert [(v.measured, v.limit, v.unit) for v in vs] == [(49_260, 40_000, "mV")]
    assert convert_measure(vs[0].measured, vs[0].unit) == 49.26
    assert vs[0].cost == pytest.approx(9_260 / 40_000)
    assert vs[0].pins == ("U2.1", "U1.1")
    assert "worst-case 1 A on all edges" in RULE.hint(vs[0])
    assert "49.26 mV (limit 40)" in RULE.hint(vs[0])
    assert "pin 1" in RULE.hint(vs[0]) and "1-D model" in RULE.hint(vs[0])
    assert [u.kind for u in ctx.unknowns] == ["NOISE-IR:copper_thickness_default"]


def test_limit_is_strict_and_below_limit_is_silent() -> None:
    assert lint(one_track(), klass(max_ir_drop_mv=49.26, max_current_a=1))[0] == []
    assert len(lint(one_track(), klass(max_ir_drop_mv=49.259, max_current_a=1))[0]) == 1


def test_stackup_thickness_is_used_when_the_file_has_one() -> None:
    spec = one_track()
    spec.core_mm = 0.2
    spec.copper_mm = 0.070
    vs, ctx = lint(spec, klass(max_ir_drop_mv=10, max_current_a=1))
    assert [v.measured for v in vs] == [24_630]
    assert ctx.unknowns == []
    assert "assumed" not in RULE.hint(vs[0])


def test_temperature_raises_resistivity() -> None:
    vs, _ = lint(one_track(), klass(max_ir_drop_mv=1, max_current_a=1), {"temp_c": 120.0})
    assert [v.measured for v in vs] == [round(49_260 * (1 + 0.00393 * 100))]


def test_missing_current_or_source_is_unknown_not_a_guess() -> None:
    vs, ctx = lint(one_track(), klass(max_ir_drop_mv=1))
    assert vs == [] and "NOISE-IR:no_current" in {u.kind for u in ctx.unknowns}
    spec = one_track()
    spec.parts[0].pads[0].pintype = None
    vs, ctx = lint(spec, klass(max_ir_drop_mv=1, max_current_a=1))
    assert vs == [] and "NOISE-IR:no_source" in {u.kind for u in ctx.unknowns}
    vs, ctx = lint(spec, klass(max_ir_drop_mv=1, max_current_a=1, source="U1.1"))
    assert len(vs) == 1


def test_unconnected_load_is_unknown() -> None:
    spec = one_track()
    spec.tracks = [trk(0, 0, 50, 0, net="VOUT")]
    vs, ctx = lint(spec, klass(max_ir_drop_mv=1, max_current_a=1))
    assert vs == [] and "NOISE-IR:unrouted" in {u.kind for u in ctx.unknowns}


def test_via_barrel_resistance_hand_value() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "VOUT", pintype="power_out")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "VOUT", pintype="power_in", layers=("B.Cu",))], at=(0, 0)),
            PartSpec("R1", [PadSpec("1", (0, 0), "X"), PadSpec("2", (5, 0), "X")], at=(20, 20)),
        ],
        tracks=[trk(20, 20, 25, 20, net="X")],
        vias=[via(0, 0, net="VOUT", size=0.6, drill=0.3)],
    )
    intent = klass(max_ir_drop_mv=0.001, source="U1.1", loads=[{"pin": "U2.1", "current_a": 10}])
    vs, _ = lint(spec, intent)
    ro, ri = Decimal("150e-6"), Decimal("130e-6")
    pi = Decimal("3.14159265358979323846264338327950288")
    r_ohm = RHO * Decimal("1.6e-3") / (pi * (ro * ro - ri * ri))
    assert [v.measured for v in vs] == [int((r_ohm * 10 * 10**6).quantize(Decimal(1)))]  # 10 A, in microvolts
    assert round(float(r_ohm) * 1000, 3) == 1.568  # mohm, the hand value


def test_via_plating_param_changes_the_barrel() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "VOUT", pintype="power_out")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "VOUT", pintype="power_in", layers=("B.Cu",))], at=(0, 0)),
            PartSpec("R1", [PadSpec("1", (0, 0), "X"), PadSpec("2", (5, 0), "X")], at=(20, 20)),
        ],
        tracks=[trk(20, 20, 25, 20, net="X")],
        vias=[via(0, 0, net="VOUT", size=0.6, drill=0.3)],
    )
    intent = klass(max_ir_drop_mv=0.001, source="U1.1", loads=[{"pin": "U2.1", "current_a": 10}])
    thin = lint(spec, intent, {"via_plating_um": 10.0})[0][0].measured
    thick = lint(spec, intent, {"via_plating_um": 20.0})[0][0].measured
    assert thin == pytest.approx(thick * (150**2 - 130**2) / (150**2 - 140**2), abs=1)


def test_pour_spreading_resistance_hand_value() -> None:
    d = 10.0
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "VOUT", pintype="power_out")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "VOUT", pintype="power_in")], at=(d, 0)),
            PartSpec("R1", [PadSpec("1", (0, 0), "X"), PadSpec("2", (5, 0), "X")], at=(20, 20)),
        ],
        tracks=[trk(20, 20, 25, 20, net="X")],
        zones=[zone("F.Cu", "VOUT", rect(-5, -5, 15, 5))],
    )
    intent = klass(max_ir_drop_mv=0.001, source="U1.1", loads=[{"pin": "U2.1", "current_a": 100}])
    vs, _ = lint(spec, intent)
    a = math.sqrt(0.6 * 0.6 / math.pi)  # equal-area radius of a 0.6 mm square pad, mm
    rs = 1.7241e-8 / 35e-6
    r = rs / (2 * math.pi) * math.acosh((d * d - 2 * a * a) / (2 * a * a))
    assert [v.measured for v in vs] == [pytest.approx(r * 100 * 1e6, abs=1)]
    assert 0.5 < r * 1e3 < 0.6  # mohm: the order of magnitude of the spec's hand value


def test_pour_term_is_zero_when_contacts_touch() -> None:
    assert _spread_exact(_mat(), 0, 600_000**2, 300_000, 300_000) == 0
    assert _spread_exact(_mat(), 0, 10_000_000**2, 300_000, 300_000) > 0


def _mat() -> Any:
    from copperlint.rules.builtin.noise_ir import _Material

    return _Material(RHO, 20_000, (35_000, 35_000), False)


def tree(
    i1: float = 1.0, i2: float = 2.0, scale: int = 1, split: bool = False
) -> tuple[BoardSpec, dict[str, Any]]:
    """Source at 0, trunk 50 mm to a junction, branch 20 mm up to L1 and 30 mm on to L2."""
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "VOUT", pintype="power_out")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "VOUT", pintype="power_in")], at=(50, 20)),
            PartSpec("U3", [PadSpec("1", (0, 0), "VOUT", pintype="power_in")], at=(80, 0)),
        ],
        tracks=[
            trk(0, 0, 50, 0, w=1.0, net="VOUT"),
            trk(50, 0, 50, 20, w=1.0, net="VOUT"),
            trk(50, 0, 80, 0, w=1.0, net="VOUT"),
        ],
    )
    if split:
        spec.tracks = [
            trk(0, 0, 25, 0, w=1.0, net="VOUT"),
            trk(25, 0, 50, 0, w=1.0, net="VOUT"),
            *spec.tracks[1:],
        ]
    intent = klass(
        max_ir_drop_mv=1,
        source="SRC.1",
        loads=[{"pin": "L1.1", "current_a": i1 * scale}, {"pin": "L2.1", "current_a": i2 * scale}],
    )
    intent["components"] = {  # aliases by footprint uuid, so renaming references changes nothing
        "SRC": {"fp_uuid": "u00000"},
        "L1": {"fp_uuid": "u00001"},
        "L2": {"fp_uuid": "u00002"},
    }
    return spec, intent


def drops(vs: Sequence[Violation]) -> dict[str, int]:
    return {v.pins[0]: v.measured for v in vs}


def test_two_loads_share_the_trunk_current() -> None:
    spec, intent = tree()
    trunk, b1, b2 = r_track_nohm(50), r_track_nohm(20), r_track_nohm(30)
    expected = {"U2.1": (trunk * 3 + b1 * 1) // 1000, "U3.1": (trunk * 3 + b2 * 2) // 1000}
    got = drops(lint(spec, intent)[0])
    assert got == {k: pytest.approx(v, abs=1) for k, v in expected.items()}
    assert got["U2.1"] == 83_742 and got["U3.1"] == 103_446


def test_doubling_every_current_doubles_every_drop() -> None:
    a = drops(lint(*tree())[0])
    b = drops(lint(*tree(scale=2))[0])
    assert {k: 2 * v for k, v in a.items()} == b


def test_splitting_a_track_keeps_the_drop_within_a_nanoohm_per_split() -> None:
    a = drops(lint(*tree())[0])
    b = drops(lint(*tree(split=True))[0])
    assert all(abs(a[k] - b[k]) <= 1 for k in a)


def test_return_path_is_added() -> None:
    spec = one_track(40.0)
    spec.parts[0].pads.append(PadSpec("2", (0, 2), "GND"))
    spec.parts[1].pads.append(PadSpec("2", (0, 2), "GND"))
    spec.tracks.append(trk(0, 2, 40, 2, w=2.0, net="GND"))
    intent = klass(max_ir_drop_mv=0.001, max_current_a=1)
    both, _ = lint(spec, intent)
    none, _ = lint(spec, intent, {"include_return": False})
    assert [v.measured for v in none] == [r_track_nohm(40) // 1000]
    assert [v.measured for v in both] == [(r_track_nohm(40) + r_track_nohm(40, 2.0)) // 1000]
    assert both[0].nets == ("VOUT", "GND")
    assert both[0].extra["return_uv"] == r_track_nohm(40, 2.0) // 1000


def test_dominant_edge_and_fix() -> None:
    spec = one_track(40.0)
    spec.tracks = [trk(0, 0, 30, 0, w=1.0, net="VOUT"), trk(30, 0, 40, 0, w=0.25, net="VOUT")]
    vs, _ = lint(spec, klass(max_ir_drop_mv=1, max_current_a=1))
    v = vs[0]
    assert v.extra["dominant_width_nm"] == nm(0.25)
    assert "the 0.25 mm track on F.Cu" in RULE.hint(v)
    act = RULE.fix_actions(v)[0]
    assert act.tool == "widen_track" and act.args["net"] == "VOUT" and float(act.args["width_mm"]) > 0.25


def test_delta_cost_is_zero() -> None:
    from soft_board_builder import move_of, prepared

    spec = one_track()
    static, pl, _ = spec.build()
    state = prepared(RULE, static, pl, intent=klass(max_ir_drop_mv=1, max_current_a=1))
    assert RULE.delta_cost(state, move_of(pl, 0, x=1)).soft == 0.0


def test_metamorphic_translation_rename_local() -> None:
    spec, intent = tree()
    model = spec.build()
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    base = perturb_run(model, ruleset, intent_doc=intent)
    assert sorted(v["measured"] for v in base["violations"] if v["rule"] == "NOISE-IR") == [83.742, 103.446]
    assert check_invariants(model, ruleset, RULE, intent_doc=intent) == []
    assert [v["unit"] for v in base["violations"] if v["rule"] == "NOISE-IR"] == ["mV", "mV"]


def test_instance_counts() -> None:
    spec, intent = tree()
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=facts_for(spec))
    vs = RULE.violations(static, pl, routing, intent, ctx)
    assert RULE.instance_counts(static, pl, routing, intent, ctx, vs) == (2, 2)


def test_report_validates_against_the_schema_with_mv() -> None:
    import json

    import jsonschema

    spec, intent = tree()
    static, pl, routing = spec.build()
    rep = lint_model(static, pl, routing, intent_doc=intent, generated_at="2026-01-01T00:00:00Z")
    schema = json.loads((ROOT / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(rep, schema)


@pytest.mark.parametrize("name", ["hasp-switchplate", "i2c-moisture-sensor", "n0183to2k"])
def test_committed_boards_run_and_are_deterministic(name: str) -> None:
    pcb = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    a = lint_board(pcb).report["body"]
    b = lint_board(pcb).report["body"]
    assert a == b
    assert a["ruleset"]["rules"]["NOISE-IR"]["status"] == "not_applicable"


def _board(name: str) -> Any:
    return load_board(next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb")))


def test_perturbation_halving_the_dominant_track_adds_its_own_drop() -> None:
    import dataclasses

    res = _board("n0183to2k")
    entry = {
        "id": "ir1",
        "status": "approved",
        "nets": ["+5V"],
        "kind": "power",
        "max_ir_drop_mv": 0.001,
        "max_current_a": 0.5,
        "source": "U4.2",
        "loads": [{"pin": "U3.1", "current_a": 0.5}],
    }
    intent = {"net_classes": [entry]}

    def body(routing: Any) -> dict[str, Any]:
        stamp = "2026-01-01T00:00:00Z"
        return lint_model(res.static, res.placement, routing, intent_doc=intent, generated_at=stamp)["body"]

    def ir(routing: Any, params: Mapping[str, Any]) -> Violation:
        ctx = RuleContext(RULE.id, 1.0, {}, params=dict(params))  # source and load come from the intent
        out = RULE.violations(res.static, res.placement, routing, intent, ctx)
        assert len(out) == 1
        return out[0]

    params = {"include_return": False}
    before = ir(res.routing, params)
    item = str(before.extra["dominant_item"])
    k = next(i for i, t in enumerate(res.routing.tracks) if t.uuid == item)
    t = res.routing.tracks[k]
    tracks = list(res.routing.tracks)
    tracks[k] = dataclasses.replace(t, width=t.width // 2)
    after = ir(dataclasses.replace(res.routing, tracks=tuple(tracks)), params)
    length_mm = math.dist(t.start, t.end) / 1e6
    own = r_track_nohm(length_mm, t.width / 1e6) * 0.5 / 1000  # microvolts at 0.5 A
    assert after.measured - before.measured == pytest.approx(own, abs=1.5)
    assert before.extra["dominant_share"] > 0
    before_body = body(res.routing)
    assert before_body["ruleset"]["rules"]["NOISE-IR"]["status"] == "ran"


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    st.lists(st.tuples(st.integers(0, 3), st.integers(-30, 30), st.integers(30, 80)), min_size=1, max_size=6)
)
def test_full_evaluation_equals_sum_of_deltas_for_unrelated_part_moves(
    moves: list[tuple[int, int, int]],
) -> None:
    spec, intent = tree()
    spec.parts += [PartSpec(f"C{i}", [PadSpec("1", (0, 0), "OTHER")], at=(40 + i, 40)) for i in range(4)]
    static, pl, routing = spec.build()
    facts = facts_for(spec)

    def cost(placement: Any) -> float:
        ctx = RuleContext(RULE.id, 3.0, {}, facts=facts)
        return sum(v.cost or 0.0 for v in RULE.violations(static, placement, routing, intent, ctx))

    state = RULE.prepare(static, pl, routing, intent, RuleContext(RULE.id, 3.0, {}, facts=facts))
    before = cost(pl)
    total = 0.0
    cur = pl
    rows = [i for i, fp in enumerate(static.footprints) if fp.ref.startswith("C")]
    for which, x, y in moves:
        row = rows[which % len(rows)]
        mv = Move((row,), (nm(x),), (nm(y),), (0,), (0,))
        total += RULE.delta_cost(state, mv).soft
        state = RULE.apply(state, mv)
        cur = cur.with_pose(row, x=nm(x), y=nm(y))
    assert cost(cur) - before == pytest.approx(total, abs=1e-12)
