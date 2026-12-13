# ruff: noqa: E501
"""PWR-IND-CLEAR: copper under a power inductor and sensitive parts near an unshielded one."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator
from routed_path_support import BoardSpec, PadSpec, PartSpec, facts_of, nm, poly, trk, via, zone
from routed_path_support import run as run_routed
from soft_board_builder import MM, Part, build, check_deltas, move_of
from soft_board_builder import run as run_soft

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Polygon
from copperlint.rules.builtin.pwr_ind_clear import PwrIndClear, shielding_from_text
from copperlint.rules.registry import REGISTRY

RULE = PwrIndClear()
SCHEMA = json.loads(
    (Path(__file__).resolve().parents[4] / "schemas" / "intent.schema.json").read_text("utf-8")
)
VALIDATOR = Draft202012Validator(SCHEMA)
PROV = {"status": "approved", "provenance": {"source": "test"}}


def regulator(**extra: Any) -> dict[str, Any]:
    return {"id": "R1", "ic": "U1", "switch_nets": ["SW"], "inductor": "L1", **PROV, **extra}


def intent(shielding: str | None = "unshielded", **extra: Any) -> dict[str, Any]:
    reg = regulator(**({"inductor_shielding": shielding} if shielding else {}), **extra)
    return {
        "regulators": [reg],
        "net_classes": [{"id": "NC", "nets": ["AN"], "kind": "sensitive", **PROV}],
    }


# --------------------------------------------------------------------------- near_sensitive


def soft_board(gap_nm: int, *, l_half: int = 2 * MM, k_side: int = 0, extra_k: bool = False) -> Any:
    """L1 (courtyard 2 * l_half square) at the origin, K1 (2 x 2 mm courtyard) ``gap_nm`` from its right edge."""
    kx = l_half + gap_nm + MM
    parts = [
        Part("L1", pads=(("1", 0, 0, "SW"), ("2", MM, 0, "VOUT")), at=(0, 0), half=(l_half, l_half)),
        Part("U1", pads=(("1", 0, 0, "SW"),), at=(0, 30 * MM), half=(MM, MM)),
        Part("K1", pads=(("1", 0, 0, "AN"),), at=(kx, 0), half=(MM, MM), side=k_side),
    ]
    if extra_k:
        parts.append(Part("K2", pads=(("1", 0, 0, "AN"),), at=(0, -(l_half + 9 * MM)), half=(MM, MM)))
    return build(parts)


def near(vs: list[Any]) -> list[Any]:
    return [v for v in vs if v.extra["kind"] == "near_sensitive"]


@pytest.mark.parametrize(("off", "fires"), [(-1, True), (0, False), (1, False)])
def test_stray_radius_limit_to_the_micrometre(off: int, fires: bool) -> None:
    # 4 mm body: radius = max(3 mm, 1.0 x 4 mm) = 4 mm
    static, pl, _ = soft_board(4 * MM + off * 1000)
    vs, _ = run_soft(RULE, static, pl, intent=intent())
    assert bool(near(vs)) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit) == (4 * MM - 1000, 4 * MM, "mm")
        assert v.extra["shielding_evidence"] == "intent inductor_shielding"
        assert v.cost == pytest.approx(1000 / (4 * MM))


@pytest.mark.parametrize(("off", "fires"), [(-1, True), (0, False)])
def test_stray_radius_floor_for_a_small_body(off: int, fires: bool) -> None:
    # 2 mm body: k x 2 mm = 2 mm is below the 3 mm floor
    static, pl, _ = soft_board(3 * MM + off * 1000, l_half=MM)
    assert bool(near(run_soft(RULE, static, pl, intent=intent())[0])) is fires


def test_semi_shielded_counts_and_shielded_does_not() -> None:
    static, pl, _ = soft_board(2 * MM)
    assert len(near(run_soft(RULE, static, pl, intent=intent("semi_shielded"))[0])) == 1
    assert run_soft(RULE, static, pl, intent=intent("shielded"))[0] == []


def test_unknown_shielding_is_listed_as_unjudged_not_passed() -> None:
    static, pl, _ = soft_board(MM)
    vs, ctx = run_soft(RULE, static, pl, intent=intent(None))
    assert vs == []
    (u,) = [u for u in ctx.unknowns if u.kind == "PWR-IND-CLEAR:shielding_unknown"]
    assert u.refs == ("L1",) and "1 inductor" in u.detail


def test_known_shielding_has_no_unjudged_entry() -> None:
    static, pl, _ = soft_board(MM)
    _, ctx = run_soft(RULE, static, pl, intent=intent("shielded"))
    assert not [u for u in ctx.unknowns if u.kind.endswith("shielding_unknown")]


def test_sides_are_ignored_and_own_parts_are_not_judged() -> None:
    static, pl, _ = soft_board(MM, k_side=1)
    (v,) = run_soft(RULE, static, pl, intent=intent())[0]
    assert v.side == "both" and v.refs == ("L1", "K1")
    # U1 shares the switch net and is the regulator's own part: never a victim
    assert all("U1" not in x.refs for x in run_soft(RULE, static, pl, intent=intent())[0])


def test_params_override_radius_and_factor() -> None:
    static, pl, _ = soft_board(5 * MM)
    assert run_soft(RULE, static, pl, intent=intent())[0] == []
    assert len(run_soft(RULE, static, pl, intent=intent(), params={"stray_body_k": 1.5})[0]) == 1
    assert len(run_soft(RULE, static, pl, intent=intent(), params={"stray_radius_mm": 5.5})[0]) == 1


def test_fix_moves_the_sensitive_part_away() -> None:
    static, pl, _ = soft_board(MM)
    (v,) = run_soft(RULE, static, pl, intent=intent())[0]
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "nudge" and fix.args["ref"] == "K1" and fix.args["dx_mm"] == pytest.approx(3.0)
    assert "K1" in RULE.hint(v) and "L1" in RULE.hint(v)


MOVE = st.tuples(
    st.integers(0, 2),
    st.integers(-12, 12),
    st.integers(-12, 12),
    st.sampled_from([0, 90_000, 45_000]),
    st.sampled_from([0, 1]),
)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(MOVE, min_size=1, max_size=8))
def test_full_equals_sum_of_deltas(seq: list[tuple[int, int, int, int, int]]) -> None:
    static, pl, _ = soft_board(2 * MM, extra_k=True)
    rows = {fp.ref: i for i, fp in enumerate(static.footprints)}
    order = [rows["L1"], rows["K1"], rows["K2"]]
    moves = [move_of(pl, order[r], x=x * MM, y=y * MM, rot=rot, side=sd) for r, x, y, rot, sd in seq]
    check_deltas(RULE, static, pl, moves, intent=intent())


# --------------------------------------------------------------------------- copper


def courtyard(half_mm: float) -> Polygon:
    h = nm(half_mm)
    return Polygon(np.array([[-h, -h], [h, -h], [h, h], [-h, h]], dtype=np.int64))


def routed(
    *,
    lib_id: str = "synth:part",
    fields: tuple[tuple[str, str], ...] = (),
    tracks: tuple[Any, ...] = (),
    vias: tuple[Any, ...] = (),
    zones: tuple[Any, ...] = (),
    copper: tuple[str, ...] = ("F.Cu", "B.Cu"),
    bottom: bool = False,
) -> Any:
    """L1 with a 4 x 4 mm courtyard centred on (10, 0): body x 8..12, y -2..2."""
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "SW", size=(0.4, 0.4))], at=(0, 0)),
            PartSpec(
                "L1",
                [
                    PadSpec("1", (-1.5, 0), "SW", size=(0.4, 0.4)),
                    PadSpec("2", (1.5, 0), "VOUT", size=(0.4, 0.4)),
                ],
                at=(10, 0),
                bottom=bottom,
            ),
        ],
        tracks=list(tracks),
        vias=list(vias),
        zones=list(zones),
        copper=copper,
    )
    static, pl, rt = spec.build()
    fps = tuple(
        replace(fp, courtyard_mount=(courtyard(2.0),), lib_id=lib_id, fields=fields) if fp.ref == "L1" else fp
        for fp in static.footprints
    )
    return replace(static, footprints=fps), pl, rt


def run_copper(board: Any, it: dict[str, Any] | None = None, **kw: Any) -> Any:
    kinds = kw.pop("kinds", {"GND": "ground"})
    return run_routed(RULE, board, intent=it or intent(), facts=facts_of(board[0], kinds=kinds), **kw)


def kinds_of(vs: list[Any]) -> list[str]:
    return sorted(v.extra["kind"] for v in vs)


@pytest.mark.parametrize(
    ("y", "fires"), [(2.1 - 0.001, True), (2.1, False), (2.1 + 0.001, False), (0.0, True)]
)
def test_trace_under_limit_to_the_micrometre(y: float, fires: bool) -> None:
    # 0.2 mm track: its edge reaches y - 0.1 mm; the body ends at y = 2 mm
    vs, _ = run_copper(routed(tracks=(trk(9, y, 11, y, net="AN"),)))
    assert bool(vs) is fires
    if fires and y == 0.0:
        (v,) = vs
        assert v.extra["kind"] == "trace_under" and v.nets == ("AN",) and v.unit == "mm2"
        want = (
            nm(2.0) * nm(0.2) + math.pi * nm(0.1) ** 2
        )  # the strip plus the two half-discs of the round ends
        assert v.measured == pytest.approx(want, rel=0.01)
        assert v.cost == pytest.approx(v.measured / (nm(4) * nm(4)))


def test_trace_under_next_layer_but_not_two_layers_away() -> None:
    cu4 = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    vs, _ = run_copper(routed(tracks=(trk(9, 0, 11, 0, net="AN", layer="In1.Cu"),), copper=cu4))
    assert [v.extra["layer"] for v in vs] == ["In1.Cu"]
    assert run_copper(routed(tracks=(trk(9, 0, 11, 0, net="AN", layer="In2.Cu"),), copper=cu4))[0] == []


def test_trace_under_any_shielding_and_unknown() -> None:
    b = routed(tracks=(trk(9, 0, 11, 0, net="AN"),))
    for s in ("shielded", "semi_shielded", "unshielded", None):
        assert kinds_of(run_copper(b, intent(s))[0]) == ["trace_under"]


def test_trace_under_skips_ground_plane_and_own_nets() -> None:
    for net in ("GND", "SW", "VOUT"):
        it = intent(output_net="VOUT")
        assert run_copper(routed(tracks=(trk(9, 0, 11, 0, net=net),)), it)[0] == []
    assert run_copper(routed(tracks=(trk(9, 0, 11, 0, net="AN"),)), kinds={"AN": "power"})[0] == []


def test_trace_under_counts_a_via_and_reports_per_net_and_layer() -> None:
    b = routed(
        tracks=(trk(9, 1, 11, 1, net="AN"), trk(9, -1, 11, -1, net="AN")), vias=(via(10, 0, net="AN"),)
    )
    vs, _ = run_copper(b)
    assert sorted(v.extra["layer"] for v in vs) == ["B.Cu", "F.Cu"]
    top = next(v for v in vs if v.extra["layer"] == "F.Cu")
    assert top.measured > 2 * nm(2.0) * nm(0.2)


def test_bottom_inductor_looks_at_its_own_and_the_next_layer() -> None:
    vs, _ = run_copper(routed(bottom=True, tracks=(trk(9, 0, 11, 0, net="AN", layer="B.Cu"),)))
    assert [v.extra["layer"] for v in vs] == ["B.Cu"]


def ground_pour(layer: str = "F.Cu", x0: float = 7.0) -> Any:
    return zone(layer, "GND", poly((x0, -5), (14, -5), (14, 5), (x0, 5)))


def test_shielded_inductor_with_ground_pour_passes_by_default() -> None:
    b = routed(zones=(ground_pour(),))
    assert run_copper(b, intent("shielded"))[0] == []
    assert run_copper(b, intent("semi_shielded"))[0] == []
    assert run_copper(b, intent(None))[0] == []
    (v,) = run_copper(b, intent("unshielded"))[0]
    assert (
        v.extra["kind"] == "pour_under"
        and v.nets == ("GND",)
        and v.measured == nm(4) * nm(4)
        and v.cost == 1.0
    )


def test_no_pour_under_modes() -> None:
    b = routed(zones=(ground_pour(),))
    assert kinds_of(run_copper(b, intent("shielded"), params={"no_pour_under": "all"})[0]) == ["pour_under"]
    assert run_copper(b, intent("unshielded"), params={"no_pour_under": "none"})[0] == []
    assert kinds_of(run_copper(b, intent(None), params={"no_pour_under": "all"})[0]) == ["pour_under"]


@pytest.mark.parametrize(("x0", "fires"), [(11.999, True), (12.0, False), (12.001, False)])
def test_pour_under_limit_to_the_micrometre(x0: float, fires: bool) -> None:
    b = routed(zones=(zone("F.Cu", "GND", poly((x0, -5), (20, -5), (20, 5), (x0, 5))),))
    assert bool(run_copper(b)[0]) is fires


def test_pour_on_an_inner_layer_is_never_judged() -> None:
    cu4 = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    b = routed(zones=(ground_pour("In1.Cu"),), copper=cu4)
    assert run_copper(b, params={"no_pour_under": "all"})[0] == []


def test_pour_of_a_signal_net_counts_too() -> None:
    b = routed(zones=(zone("F.Cu", "AN", poly((9, -1), (11, -1), (11, 1), (9, 1))),))
    (v,) = run_copper(b)[0]
    assert v.nets == ("AN",) and v.measured == nm(2) * nm(2)


def test_copper_fix_actions_and_hint() -> None:
    (v,) = run_copper(routed(tracks=(trk(9, 0, 11, 0, net="AN"),)))[0]
    assert RULE.fix_actions(v)[0].tool == "reroute_hint" and "AN" in RULE.hint(v)
    (p,) = run_copper(routed(zones=(ground_pour(),)))[0]
    assert RULE.fix_actions(p)[0].args["change"] == "cut_out_pour"


# --------------------------------------------------------------------------- shielding evidence


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("Inductor_SMD:L_Bourns_SRP7028CC_Unshielded", "unshielded"),
        ("XAL4020 semi-shielded", "semi_shielded"),
        ("Shielded power inductor", "shielded"),
        ("L_unshielded_and_shielded", None),
        ("L_7x7", None),
        ("misshielded", None),
    ],
)
def test_shielding_words(text: str, want: str | None) -> None:
    assert shielding_from_text(text) == want


def test_shielding_read_from_the_footprint_is_named_in_the_finding() -> None:
    b = routed(lib_id="Inductor_SMD:L_Unshielded_7x7", zones=(ground_pour(),))
    (v,) = run_copper(b, intent(None))[0]
    assert v.extra["shielding"] == "unshielded" and "footprint name" in v.extra["shielding_evidence"]
    b = routed(fields=(("Value", "4.7uH Shielded"),), zones=(ground_pour(),))
    assert run_copper(b, intent(None))[0] == []


def test_entry_overrides_the_footprint_and_ambiguity_stays_unknown() -> None:
    b = routed(lib_id="L_Shielded", zones=(ground_pour(),))
    assert kinds_of(run_copper(b, intent("unshielded"))[0]) == ["pour_under"]
    amb = routed(lib_id="L_Shielded", fields=(("Value", "Unshielded"),), zones=(ground_pour(),))
    vs, ctx = run_copper(amb, intent(None))
    assert vs == [] and any(u.kind.endswith("shielding_unknown") for u in ctx.unknowns)


def test_unfilled_zone_is_unknown_not_clear() -> None:
    z = replace(ground_pour(), filled=(), is_filled=False)
    vs, ctx = run_copper(routed(zones=(z,)))
    assert vs == [] and any(u.kind.endswith("fill_unknown") for u in ctx.unknowns)


# --------------------------------------------------------------------------- contract and plumbing


def test_registered_with_both_stage_and_no_routing_need() -> None:
    rule = REGISTRY.get("PWR-IND-CLEAR")
    assert rule.needs == frozenset() and rule.tier == "SOFT"


def test_not_applicable_without_an_inductor() -> None:
    static, pl, _ = soft_board(MM)
    vs, ctx = run_soft(RULE, static, pl, intent={})
    assert vs == [] and ctx.not_applicable_reason is not None


def test_determinism() -> None:
    b = routed(tracks=(trk(9, 0, 11, 0, net="AN"),), zones=(ground_pour(),))
    first = [(v.discriminator, v.measured, v.cost, v.at) for v in run_copper(b)[0]]
    assert first and first == [(v.discriminator, v.measured, v.cost, v.at) for v in run_copper(b)[0]]
    static, pl, _ = soft_board(MM)
    one = [(v.discriminator, v.measured, v.cost) for v in run_soft(RULE, static, pl, intent=intent())[0]]
    assert one == [
        (v.discriminator, v.measured, v.cost) for v in run_soft(RULE, static, pl, intent=intent())[0]
    ]


def errors(reg: dict[str, Any]) -> list[str]:
    doc = {"schema": "copperlint/intent@0", "regulators": [reg]}
    return sorted(
        e.message
        for e in VALIDATOR.iter_errors(doc)
        if "regulators" in "/".join(map(str, e.absolute_path)) or "inductor_shielding" in e.message
    )


@pytest.mark.parametrize("value", ["shielded", "semi_shielded", "unshielded"])
def test_schema_accepts_the_field(value: str) -> None:
    reg = {
        "id": "R1",
        "ic": "U1",
        "switch_nets": ["SW"],
        "inductor": "L1",
        "inductor_shielding": value,
        **PROV,
    }
    assert not [m for m in errors(reg) if "inductor_shielding" in m or "not valid under" in m]


@pytest.mark.parametrize("value", ["Shielded", "unknown", "", 3])
def test_schema_rejects_a_bad_value(value: Any) -> None:
    reg = {
        "id": "R1",
        "ic": "U1",
        "switch_nets": ["SW"],
        "inductor": "L1",
        "inductor_shielding": value,
        **PROV,
    }
    assert any(repr(value) in m for m in errors(reg))
