from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, run, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.sym_diff import SymDiff
from copperlint.rules.registry import REGISTRY

RULE = SymDiff()
GAP = 0.5


def entry(**extra: Any) -> dict[str, Any]:
    e = {
        "id": "S1",
        "nets": ["AIN_P", "AIN_N"],
        "status": "approved",
        "provenance": {"source": "test"},
        **extra,
    }
    return {"symmetric_pairs": [e]}


def board(
    p: list[tuple[float, float, float, float, float, str]] | None = None,
    n: list[tuple[float, float, float, float, float, str]] | None = None,
    vias: list[Any] | None = None,
    n_end_dx: float = 0.0,
) -> BoardSpec:
    """Two legs from J1 to U1, 20 mm. Segments are (x0, y0, x1, y1, width, layer)."""
    p = p or [(0, 0, 20, 0, 0.2, "F.Cu")]
    n = n or [(0, GAP, 20 + n_end_dx, GAP, 0.2, "F.Cu")]
    parts = [
        PartSpec(
            "J1",
            [
                PadSpec("1", (0, 0), "AIN_P", size=(0.2, 0.2)),
                PadSpec("2", (0, GAP), "AIN_N", size=(0.2, 0.2)),
            ],
        ),
        PartSpec(
            "U1",
            [
                PadSpec("1", (0, 0), "AIN_P", size=(0.2, 0.2)),
                PadSpec("2", (n_end_dx, GAP), "AIN_N", size=(0.2, 0.2)),
            ],
            at=(20, 0),
        ),
    ]
    tracks = [trk(a, b, c, d, w, lay, "AIN_P") for a, b, c, d, w, lay in p]
    tracks += [trk(a, b, c, d, w, lay, "AIN_N") for a, b, c, d, w, lay in n]
    return BoardSpec(parts=parts, tracks=tracks, vias=vias or [])


def by_check(vs: list[Any]) -> dict[str, Any]:
    return {str(v.extra["check"]): v for v in vs}


def test_registered_routed() -> None:
    assert REGISTRY.get("SYM-DIFF").needs == frozenset({"tracks"})


def test_equal_legs_are_clean_and_count_four_checks() -> None:
    b = board().build()
    vs, ctx = run(RULE, b, intent=entry())
    assert vs == [] and ctx.not_applicable_reason is None
    assert RULE.instance_counts(*b, entry(), ctx, vs) == (4, 0)


def test_not_applicable_without_nets() -> None:
    vs, ctx = run(RULE, board().build(), intent={})
    assert vs == [] and ctx.not_applicable_reason is not None


@pytest.mark.parametrize(("dx", "fires"), [(0.999, False), (1.0, False), (1.001, True)])
def test_length_limit_is_strict(dx: float, fires: bool) -> None:
    vs, _ = run(RULE, board(n_end_dx=dx).build(), intent=entry())
    got = by_check(vs)
    assert ("length" in got) is fires
    if fires:
        v = got["length"]
        assert (v.measured, v.limit, v.unit) == (nm(20 + dx) - nm(20), nm(1.0), "mm")
        assert v.extra["longer"] == "AIN_N"


def test_entry_limit_replaces_the_default() -> None:
    b = board(n_end_dx=0.3).build()
    assert "length" not in by_check(run(RULE, b, intent=entry())[0])
    vs, _ = run(RULE, b, intent=entry(max_length_diff_mm=0.29))
    v = by_check(vs)["length"]
    assert (v.limit_ref.layer, v.limit_ref.entry) == ("instance", "symmetric_pairs/S1")


def test_width_difference_fires_at_zero_limit() -> None:
    vs, _ = run(RULE, board(n=[(0, GAP, 20, GAP, 0.3, "F.Cu")]).build(), intent=entry())
    v = by_check(vs)["width"]
    assert (v.measured, v.limit, v.extra["wider"]) == (nm(0.1), 0, "AIN_N")


def test_layer_difference_and_via_asymmetry() -> None:
    p: list[Any] = [(0, 0, 20, 0, 0.2, "F.Cu")]
    n: list[Any] = [(0, GAP, 8, GAP, 0.2, "F.Cu"), (8, GAP, 20, GAP, 0.2, "B.Cu")]
    b = board(p, n, vias=[via(8, GAP, "AIN_N")])
    # N ends on B.Cu: put its U1 pad on B.Cu as well
    spec = b
    spec.parts[1].pads[1].layers = ("B.Cu",)
    spec.parts[1].pads[1].at = (0.0, GAP)
    got = by_check(run(RULE, spec.build(), intent=entry())[0])
    assert got["vias"].measured == 1 and (got["vias"].extra["p_vias"], got["vias"].extra["n_vias"]) == (0, 1)
    assert got["layers"].measured == pytest.approx(nm(12), abs=2)
    assert got["layers"].limit == nm(1.0)


def test_unmeasurable_legs_are_unknowns() -> None:
    spec = board()
    spec.tracks = [t for t in spec.tracks if t.net != "AIN_N"]
    vs, ctx = run(RULE, spec.build(), intent=entry())
    assert vs == [] and any(u.kind.startswith("SYM-DIFF:") for u in ctx.unknowns)


def test_proposed_entry_is_ignored() -> None:
    intent = entry()
    intent["symmetric_pairs"][0]["status"] = "proposed"
    vs, ctx = run(RULE, board(n_end_dx=5).build(), intent=intent)
    assert vs == [] and ctx.not_applicable_reason is not None


def test_translation_does_not_change_the_findings() -> None:
    base = run(RULE, board(n_end_dx=2.0).build(), intent=entry())[0]
    moved = board(n_end_dx=2.0)
    for part in moved.parts:
        part.at = (part.at[0] + 7.0, part.at[1] + 3.0)
    moved.tracks = [
        trk(t.start[0] / 1e6 + 7.0, t.start[1] / 1e6 + 3.0, t.end[0] / 1e6 + 7.0, t.end[1] / 1e6 + 3.0,
            t.width / 1e6, t.layer, t.net)
        for t in moved.tracks
    ]  # fmt: skip
    after = run(RULE, moved.build(), intent=entry())[0]
    assert [(v.discriminator, v.measured, v.limit) for v in base] == [
        (v.discriminator, v.measured, v.limit) for v in after
    ]


def test_hint_and_fix_name_the_pair() -> None:
    vs, _ = run(RULE, board(n_end_dx=2.0).build(), intent=entry())
    v = by_check(vs)["length"]
    assert "AIN_P/AIN_N" in RULE.hint(v) and RULE.fix_actions(v)[0].tool == "reroute_hint"
