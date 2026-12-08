"""IMPEDANCE: widths against a target from the stack-up, fab width table, pair gap, neck-down."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from limits_support import source
from perturb import check_invariants
from perturb import run as perturb_run
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, trk, zone
from soft_board_builder import move_of, prepared, run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core import impedance as imp
from copperlint.core.model import StackLayer, StackUp
from copperlint.pipeline import lint_board
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.impedance import Impedance
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = Impedance()
ROOT = Path(__file__).resolve().parents[4]
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
OUTLINE = rect(-5, -10, 40, 10)
PROV = {"by": "human"}
H = 200_000  # nm, F.Cu to In1.Cu
ER = 4300


MASK = imp.Coat(20_000, 3500)


def stack(mask: imp.Coat | None = MASK) -> StackUp:
    rows: list[StackLayer] = []
    if mask is not None:
        rows.append(
            StackLayer("F.Mask", "soldermask", thickness=mask.thickness, epsilon_r_milli=mask.er_milli)
        )
    for i, n in enumerate(FOUR):
        rows.append(StackLayer(n, "copper", thickness=35_000))
        if i < 3:
            rows.append(StackLayer(f"d{i}", "core", thickness=H if i != 1 else 1_000_000, epsilon_r_milli=ER))
    if mask is not None:
        rows.append(
            StackLayer("B.Mask", "soldermask", thickness=mask.thickness, epsilon_r_milli=mask.er_milli)
        )
    return StackUp(tuple(rows), 1_600_000, from_file=True)


def w50() -> int:
    w = imp.width_for(50_000, lambda w: imp.microstrip(w, H, 35_000, ER, MASK))
    assert w is not None
    return w


def board(
    width_nm: int | None = None, *, with_stack: bool = True, planes: bool = True, extra: Sequence[Any] = ()
) -> tuple[Any, Any, Any]:
    w = width_nm if width_nm is not None else w50()
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "SIG", layers=("F.Cu",))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "SIG", layers=("F.Cu",))], at=(20, 0)),
        ],
        tracks=[trk(0, 0, 20, 0, w=w / 1e6, net="SIG"), *extra],
        zones=[zone("In1.Cu", "GND", OUTLINE), zone("In2.Cu", "+3V3", OUTLINE)] if planes else [],
        copper=FOUR,
        outline=OUTLINE,
    )
    static, pl, routing = spec.build()
    if with_stack:
        static = dataclasses.replace(static, stackup=stack())
    return static, pl, routing


def cls(**kw: Any) -> dict[str, Any]:
    return {
        "net_classes": [
            {"id": "c1", "status": "approved", "provenance": PROV, "nets": ["SIG"], "impedance_ohm": 50, **kw}
        ]
    }


def lint(
    model: tuple[Any, Any, Any],
    intent: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    fab: Mapping[str, Any] | None = None,
) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = model
    ctx = RuleContext(RULE.id, 1.0, dict(fab or {}), facts=simple_facts(static), params=dict(params or {}))
    return RULE.violations(static, pl, routing, intent if intent is not None else cls(), ctx), ctx


def test_registered_and_routing_only() -> None:
    assert "IMPEDANCE" in REGISTRY and RULE.holds_routing and RULE.needs == {"tracks", "zones"}


def test_on_target_width_is_clean_and_wrong_width_fires() -> None:
    assert lint(board())[0] == []
    (v,) = lint(board(int(w50() * 0.7)))[0]
    assert v.extra["check"] == "width" and v.extra["sign"] == "high"
    assert v.nets == ("SIG",) and v.extra["layer"] == "F.Cu"
    assert v.extra["accuracy_pct"] == 5.0 and v.extra["source"] == "closed_form"
    assert abs(v.extra["want_mm"] - w50() / 1e6) <= 0.001  # fix width hits the target
    assert RULE.fix_actions(v)[0].tool == "widen_track" and "closed form" in RULE.hint(v)
    (w,) = lint(board(int(w50() * 1.5)))[0]
    assert w.extra["sign"] == "low"


@pytest.mark.parametrize(("tol", "fires"), [(3.0, True), (30.0, False)])
def test_class_tolerance_decides(tol: float, fires: bool) -> None:
    vs, _ = lint(board(int(w50() * 0.85)), cls(impedance_tol_pct=tol))
    assert bool(vs) is fires


def test_tolerance_limit_boundary() -> None:
    w = int(w50() * 0.85)
    z = imp.microstrip(w, H, 35_000, ER, MASK).z0_mohm
    dev_pct = abs(z - 50_000) / 500.0
    assert lint(board(w), cls(impedance_tol_pct=dev_pct + 0.01))[0] == []
    assert len(lint(board(w), cls(impedance_tol_pct=dev_pct - 0.01))[0]) == 1


def test_instance_limit_on_default_tolerance() -> None:
    w = int(w50() * 0.9)
    assert lint(board(w))[0] == []
    lim = {
        "id": "L1", "rule": "IMPEDANCE", "param": "default_tol_pct", "value": 2.0,
        "on": {"net": "SIG"}, "provenance": PROV, "status": "approved",
    }  # fmt: skip
    (v,) = lint(board(w), {**cls(), "limits": [lim]})[0]
    assert source(v)["layer"] == "instance"


def test_short_runs_are_not_judged() -> None:
    assert lint(board(int(w50() * 0.5)), params={"min_run_mm": 25.0})[0] == []


def test_no_target_or_no_stackup_is_not_applicable() -> None:
    assert lint(board(), {})[1].not_applicable_reason
    assert lint(board(with_stack=False))[1].not_applicable_reason
    proposed = cls()
    proposed["net_classes"][0]["status"] = "proposed"
    assert lint(board(), proposed)[1].not_applicable_reason


def test_layer_without_reference_plane_is_unknown_not_clean() -> None:
    vs, ctx = lint(board(int(w50() * 0.5), planes=False))
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["IMPEDANCE:no_reference"]


def test_fab_width_table_overrides_the_calculation() -> None:
    fab = {"impedance": {"width_table": [{"layer": "F.Cu", "z0_ohm": 50, "width_mm": 0.30}]}}
    # 0.30 mm table width: the closed-form 50 ohm width (about 0.36 mm here) would pass a 0.36 mm track
    # and fail a 0.30 mm one by a different rule; with the table, 0.30 passes and 0.36 fires
    assert lint(board(300_000), fab=fab)[0] == []
    (v,) = lint(board(w50()), fab=fab)[0]
    assert v.extra["source"] == "fab_width_table" and v.extra["want_mm"] == pytest.approx(0.3)
    # the table also works with no stack-up in the file
    assert not lint(board(300_000, with_stack=False), fab=fab)[1].not_applicable_reason


def neck_extra(len_mm: float) -> list[Any]:
    return [trk(20, 0, 20 + len_mm, 0, w=0.08, net="SIG")]


@pytest.mark.parametrize(("ln", "fires"), [(4.9, False), (5.0, False), (5.1, True)])
def test_neck_down_limit(ln: float, fires: bool) -> None:
    vs, _ = lint(board(extra=neck_extra(ln)), params={"min_run_mm": 50.0})
    necks = [v for v in vs if v.extra["check"] == "neck"]
    assert bool(necks) is fires
    if fires:
        assert necks[0].unit == "mm" and necks[0].limit == nm(5.0) and necks[0].measured == nm(ln)
        assert RULE.fix_actions(necks[0])[0].tool == "reroute_hint"


def pair_board(gap_mm: float, w_mm: float = 0.15) -> tuple[Any, Any, Any]:
    spec = BoardSpec(
        parts=[
            PartSpec(
                "R1",
                [PadSpec("1", (0, 0), "D+", layers=("F.Cu",)), PadSpec("2", (0, 1), "D-", layers=("F.Cu",))],
                at=(0, 0),
            ),
            PartSpec(
                "R2",
                [PadSpec("1", (0, 0), "D+", layers=("F.Cu",)), PadSpec("2", (0, 1), "D-", layers=("F.Cu",))],
                at=(20, 0),
            ),
        ],
        tracks=[
            trk(0, 0, 20, 0, w=w_mm, net="D+"),
            trk(0, w_mm + gap_mm, 20, w_mm + gap_mm, w=w_mm, net="D-"),
        ],
        zones=[zone("In1.Cu", "GND", OUTLINE), zone("In2.Cu", "+3V3", OUTLINE)],
        copper=FOUR,
        outline=OUTLINE,
    )
    static, pl, routing = spec.build()
    return dataclasses.replace(static, stackup=stack()), pl, routing


def pair_intent(zd: float = 90, **kw: Any) -> dict[str, Any]:
    return {
        "net_classes": [
            {
                "id": "u",
                "status": "approved",
                "provenance": PROV,
                "nets": ["D+", "D-"],
                "diff_impedance_ohm": zd,
                **kw,
            }
        ],
        "diff_pairs": [{"id": "p", "status": "approved", "provenance": PROV, "p": "D+", "n": "D-"}],
    }


def test_pair_impedance_from_width_and_measured_gap() -> None:
    z = imp.diff_microstrip(nm(0.15), nm(0.2), H, 35_000, ER, MASK).z0_ohm
    vs, _ = lint(pair_board(0.2), pair_intent(z))
    assert vs == []
    (v,) = lint(pair_board(0.2), pair_intent(z * 1.3))[0]
    assert v.extra["check"] == "pair" and v.extra["gap_mm"] == pytest.approx(0.2, abs=0.001)
    assert v.extra["accuracy_pct"] == 10.0 and v.nets == ("D+", "D-")
    assert "pair D+/D-" in RULE.hint(v)


def test_pair_without_coupled_run_is_not_judged() -> None:
    assert lint(pair_board(5.0), pair_intent(150))[0] == []


def test_delta_cost_is_zero() -> None:
    static, pl, routing = board()
    state = prepared(RULE, static, pl, facts=simple_facts(static))
    assert RULE.delta_cost(state, move_of(pl, 0, x=1)).soft == 0.0


def test_metamorphic_translation_rename_local() -> None:
    model = board(int(w50() * 0.7))
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    base = perturb_run(model, ruleset, intent_doc=cls())
    assert base["ruleset"]["rules"]["IMPEDANCE"]["status"] == "ran"
    assert check_invariants(model, ruleset, RULE, intent_doc=cls()) == []


def test_instance_counts() -> None:
    static, pl, routing = board(int(w50() * 0.7))
    vs, ctx = run(RULE, static, pl, routing, facts=simple_facts(static), intent=cls())
    assert RULE.instance_counts(static, pl, routing, cls(), ctx, vs) == (1, 1)


@pytest.mark.parametrize("name", ["hasp-switchplate", "i2c-moisture-sensor", "n0183to2k"])
def test_committed_boards_report_not_applicable_without_targets(name: str) -> None:
    pcb = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    a = lint_board(pcb).report["body"]
    assert a["ruleset"]["rules"]["IMPEDANCE"]["status"] == "not_applicable"


def _model(stack_up: StackUp, w: int) -> tuple[Any, Any, Any]:
    static, pl, routing = board(w)
    return dataclasses.replace(static, stackup=stack_up), pl, routing


def test_mask_from_the_stackup_is_used_and_reported() -> None:
    w = int(w50() * 0.7)
    (v,) = lint(_model(stack(), w))[0]
    assert v.extra["mask"] == "stackup" and v.extra["mask_um"] == 20.0 and v.extra["mask_dk"] == 3.5
    assert "solder mask 20 um" in RULE.hint(v)


def test_mask_changes_the_result_by_the_modelled_amount() -> None:
    w = w50()
    bare = imp.microstrip(w, H, 35_000, ER).z0_ohm
    masked = imp.microstrip(w, H, 35_000, ER, MASK).z0_ohm
    assert bare - masked > 1.0
    # a width on target for the masked line is flagged when the stack-up says there is no mask (bare: ~53 ohm)
    nomask = stack(None)
    assert lint(_model(nomask, w), params={"default_mask_um": 0.0})[0] == []  # +-10 % still holds
    vs, _ = lint(_model(nomask, w), cls(impedance_tol_pct=1.0), {"default_mask_um": 0.0})
    assert (
        len(vs) == 1
        and vs[0].extra["mask"] == "none"
        and vs[0].extra["z_ohm"] == pytest.approx(bare, abs=0.01)
    )


def test_default_mask_is_used_when_the_stackup_lists_none() -> None:
    (v,) = lint(_model(stack(None), int(w50() * 0.7)))[0]
    assert v.extra["mask"] == "default" and v.extra["mask_um"] == 20.0 and v.extra["mask_dk"] == 3.5
    (u,) = lint(
        _model(stack(None), int(w50() * 0.7)), params={"default_mask_um": 30.0, "default_mask_dk": 4.0}
    )[0]
    assert u.extra["mask_um"] == 30.0 and u.extra["mask_dk"] == 4.0 and u.extra["z_ohm"] < v.extra["z_ohm"]


def test_partial_mask_layer_is_completed_from_the_default() -> None:
    rows = list(stack().layers)
    rows[0] = StackLayer("F.Mask", "soldermask", thickness=15_000)  # no permittivity listed
    su = StackUp(tuple(rows), 1_600_000, from_file=True)
    (v,) = lint(_model(su, int(w50() * 0.7)))[0]
    assert v.extra["mask"] == "stackup+default" and v.extra["mask_um"] == 15.0 and v.extra["mask_dk"] == 3.5


def test_inner_layers_never_get_a_mask() -> None:
    from copperlint.rules.builtin._stack import layer_geometry

    geoms = layer_geometry(stack(), imp.Coat(20_000, 3500))
    assert geoms is not None
    assert [g.mask is not None for g in geoms] == [True, False, False, True]
    assert geoms[0].mask_source == "stackup" and geoms[3].mask_source == "stackup"
