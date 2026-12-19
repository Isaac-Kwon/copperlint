"""Recall generators of the rules that had none: each injected defect fires its rule, the controls and the clean
boards stay quiet. Boards are built in code (the rules need approved intent that no committed fixture carries)."""

# ruff: noqa: E501
from __future__ import annotations

from typing import Any

import pytest
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, trk
from routed_path_support import poly, zone
from switcher_support import intent as sw_intent
from switcher_support import regulator, stage

from copperlint.pipeline import default_ruleset
from copperlint.tools import defects as D


def make_ctx(
    board: Any,
    intent: dict[str, Any],
    roles: dict[str, str] | None = None,
    kinds: dict[str, str] | None = None,
    planes: tuple[str, ...] = (),
) -> D.BoardCtx:
    static, pl, routing = board
    facts = facts_of(static, roles, kinds)
    for n in facts["nets"]:
        n["plane_net"] = n["name"] in planes
    rs = D.default_run_ruleset(default_ruleset())
    base = D.lint_state(static, pl, routing, intent, facts, rs)
    ctx = D.BoardCtx("syn", static, pl, routing, intent, facts, base, D.Limits.of(rs, intent, routing), "0")
    ctx.ruleset = rs
    return ctx


def outcomes(ctx: D.BoardCtx, kind: str, variants: int = 1) -> list[tuple[str, str]]:
    assert ctx.ruleset is not None
    out: list[tuple[str, str]] = []
    for r in D.generate(ctx, [kind], variants):
        if isinstance(r, D.Skip):
            out.append((r.magnitude, "skipped: " + r.reason))
        else:
            out.append((r.magnitude, "detected" if D.run_defect(ctx, r, ctx.ruleset).detected else "missed"))
    return out


def assert_recall(ctx: D.BoardCtx, kind: str) -> None:
    res = outcomes(ctx, kind)
    assert res, kind
    assert {v for k, v in res if "control" not in k} == {"detected"}, res
    assert all(v != "detected" for k, v in res if "control" in k), res


def test_every_kind_names_its_rule() -> None:
    for kind, rule in {
        "pingnd_wrong": "MS-PIN-GND", "star_shared": "STAR-RETURN", "kelvin_shared": "REF-KELVIN",
        "digaway_parallel": "MS-DIG-AWAY", "stack_overlap": "MS-STACK-OVERLAP", "fb_near_switch": "PWR-FB-ROUTE",
        "loop_via": "PWR-LOOP-VIA", "loop_noplane": "PWR-LOOP-IMAGE",
    }.items():  # fmt: skip
        assert D.RULE_OF_KIND[kind] == rule and kind in D.GENERATORS


# ---- MS-PIN-GND


def pingnd_ctx(policy: str = "all_to_analog") -> D.BoardCtx:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (2, 0), "AGND")], at=(0, 0)),
            PartSpec("C1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (1, 0), "DGND")], at=(10, 0)),
        ],
    )
    b = finish(spec, functions={"U1.1": "AGND", "U1.2": "DGND"})
    it = {
        "data_converters": [
            entry(id="ADC1", part="U1", ground_pin_policy=policy, analog_ground_nets=["AGND"])
        ]
    }
    return make_ctx(b, it, {"U1": "ic"}, {"AGND": "ground", "DGND": "ground"})


def test_pingnd_wrong_net_is_found() -> None:
    assert_recall(pingnd_ctx(), "pingnd_wrong")


def test_pingnd_clean_board_is_quiet() -> None:
    ctx = pingnd_ctx()
    assert [v for v in ctx.baseline["violations"] if v["rule"] == "MS-PIN-GND"] == []


def test_pingnd_without_intent_skips() -> None:
    ctx = pingnd_ctx()
    ctx.intent = {}
    assert all(s.startswith("skipped") for _, s in outcomes(ctx, "pingnd_wrong"))


# ---- STAR-RETURN and REF-KELVIN


def star_ctx() -> D.BoardCtx:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "GND")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "GND")], at=(20, 0)),
            PartSpec("U3", [PadSpec("1", (0, 0), "GND")], at=(10, 5)),
        ],
        tracks=[trk(0, 0, 20, 0, w=0.5, net="GND"), trk(10, 5, 0, 0, w=0.3, net="GND")],
    )
    gd = entry(
        id="GD1",
        domains=[{"name": "ground", "nets": ["GND"]}],
        star_point="U1.1",
        sense_pins=["U2.1"],
        return_pins=["U3.1"],
    )
    return make_ctx(finish(spec), {"ground_domains": [gd]}, {"U1": "ic", "U2": "ic", "U3": "ic"})


def kelvin_ctx() -> D.BoardCtx:
    spec = BoardSpec(
        parts=[
            PartSpec("UR", [PadSpec("1", (0, 3), "VREF"), PadSpec("2", (0, 0), "GND")], at=(0, 0)),
            PartSpec("U1", [PadSpec("1", (0, 3), "VREF"), PadSpec("2", (0, 0), "GND")], at=(20, 0)),
            PartSpec("U3", [PadSpec("1", (0, 0), "GND")], at=(10, 5)),
        ],
        tracks=[trk(0, 0, 20, 0, w=0.4, net="GND"), trk(10, 5, 20, 0, w=0.3, net="GND")],
    )
    ref = entry(
        id="R1", part="UR", output_pin="UR.1", ground_pin="UR.2", load_pins=["U1.1"], return_pin="U1.2"
    )
    return make_ctx(finish(spec), {"references": [ref]}, {"UR": "ic", "U1": "ic", "U3": "ic"})


@pytest.mark.parametrize(
    ("build", "kind", "rule"),
    [(star_ctx, "star_shared", "STAR-RETURN"), (kelvin_ctx, "kelvin_shared", "REF-KELVIN")],
)
def test_shared_return_is_found_and_the_clean_board_is_quiet(build: Any, kind: str, rule: str) -> None:
    ctx = build()
    assert [v for v in ctx.baseline["violations"] if v["rule"] == rule] == []
    assert outcomes(ctx, kind) == [("shared", "detected")]


# ---- MS-DIG-AWAY and MS-STACK-OVERLAP


def mixed_board(clk_layer: str) -> Any:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), "SCLK")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK")], at=(80, 0)),
        ],
        tracks=[trk(0, 0, 60, 0, w=0.2, net="AIN"), trk(70, 10, 80, 10, w=0.2, layer=clk_layer, net="CLK")],
    )
    return finish(spec)


def test_digaway_sweep_fires_and_control_is_quiet() -> None:
    it = {
        "data_converters": [entry(id="ADC1", part="U1", analog_pins=["U1.1"], digital_pins=["U1.2"])],
        "net_classes": [entry(id="N1", nets=["CLK"], kind="clock")],
    }
    ctx = make_ctx(mixed_board("F.Cu"), it, {"U1": "ic", "U2": "ic"})
    assert [v for v in ctx.baseline["violations"] if v["rule"] == "MS-DIG-AWAY"] == []
    assert_recall(ctx, "digaway_parallel")


def test_stack_overlap_sweep_fires_and_control_is_quiet() -> None:
    it = {
        "net_classes": [entry(id="A", nets=["AIN"], kind="analog"), entry(id="D", nets=["CLK"], kind="clock")]
    }
    ctx = make_ctx(mixed_board("B.Cu"), it)
    assert [v for v in ctx.baseline["violations"] if v["rule"] == "MS-STACK-OVERLAP"] == []
    assert_recall(ctx, "stack_overlap")


# ---- PWR-FB-ROUTE


def test_fb_near_switch_sweep_fires_and_control_is_quiet() -> None:
    spec = stage(None)
    spec.tracks.append(trk(0, 5, 0, 12, net="FB"))
    reg = regulator(feedback_pin="U1.2", feedback_net="FB", divider=["R1"], inductor="L1", output_net="VOUT")
    ctx = make_ctx(spec.build(), sw_intent(reg))
    assert [v for v in ctx.baseline["violations"] if v["rule"] == "PWR-FB-ROUTE"] == []
    assert_recall(ctx, "fb_near_switch")


# ---- PWR-LOOP-VIA and PWR-LOOP-IMAGE


def loop_ctx(plane: bool = True) -> D.BoardCtx:
    parts = [
        PartSpec(
            "Q1", [PadSpec("1", (0, 0), "VIN", size=(0.5, 0.5)), PadSpec("2", (1, 0), "GND", size=(0.5, 0.5))]
        ),
        PartSpec(
            "C1",
            [PadSpec("1", (0, 0), "VIN", size=(0.5, 0.5)), PadSpec("2", (1, 0), "GND", size=(0.5, 0.5))],
            at=(0, 6),
        ),
    ]
    zones = [zone("B.Cu", "GND", poly((-5, -5), (200, -5), (200, 200), (-5, 200)))] if plane else []
    spec = BoardSpec(
        parts=parts,
        tracks=[trk(0, 0, 0, 6, net="VIN"), trk(1, 0, 1, 6, net="GND")],
        zones=zones,
        plane_nets=("GND",),
    )
    it = {"hot_loops": [entry(id="HL", pins=["Q1.1", "C1.1", "C1.2", "Q1.2"])]}
    return make_ctx(spec.build(), it, kinds={"GND": "ground"}, planes=("GND",))


def test_loop_via_detour_is_found() -> None:
    ctx = loop_ctx()
    assert [v for v in ctx.baseline["violations"] if v["rule"] == "PWR-LOOP-VIA"] == []
    assert outcomes(ctx, "loop_via") == [("detour", "detected")]


def test_loop_noplane_is_found_and_the_planed_board_is_quiet() -> None:
    ctx = loop_ctx()
    assert [v for v in ctx.baseline["violations"] if v["rule"] == "PWR-LOOP-IMAGE"] == []
    assert outcomes(ctx, "loop_noplane") == [("no_plane", "detected")]


def test_loop_noplane_skips_without_a_plane() -> None:
    assert all(s.startswith("skipped") for _, s in outcomes(loop_ctx(plane=False), "loop_noplane"))
