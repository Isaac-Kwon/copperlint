from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from routed_path_support import BoardSpec, PadSpec, PartSpec, facts_of, nm, run, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Track
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import Move, RuleContext, Violation
from copperlint.rules.builtin.diff_couple import DiffCouple
from copperlint.rules.registry import REGISTRY

RULE = DiffCouple()
ROOT = Path(__file__).resolve().parents[4]
GAP = 0.35  # centre distance of the two nets; edge gap 0.15 mm at 0.2 mm tracks
QUIET = {"max_skew_mm": 50.0, "max_uncoupled_mm": 50.0}
Xf = Callable[[float, float], tuple[float, float]]


def ident(x: float, y: float) -> tuple[float, float]:
    return (x, y)


def pair_intent(p: str = "USB_P", n: str = "USB_N", **extra: Any) -> dict[str, Any]:
    entry = {"id": "D1", "p": p, "n": n, "status": "approved", "provenance": {"source": "test"}, **extra}
    return {"diff_pairs": [entry]}


def seg(x0: float, y0: float, x1: float, y1: float, net: str, layer: str = "F.Cu", f: Xf = ident) -> Track:
    (a, b), (c, d) = f(x0, y0), f(x1, y1)
    return trk(a, b, c, d, layer=layer, net=net)


def board(
    p_segs: Sequence[tuple[float, float, float, float]] | None = None,
    n_segs: Sequence[tuple[float, float, float, float]] | None = None,
    *,
    n_end_dx: float = 0.0,
    n_start_y: float = GAP,
    f: Xf = ident,
    pn: tuple[str, str] = ("USB_P", "USB_N"),
    layers: dict[str, str] | None = None,
    n_layer: str = "F.Cu",
    extra_tracks: list[Track] | None = None,
    vias: list[Any] | None = None,
    end_layer: str = "F.Cu",
) -> BoardSpec:
    """J1 at the origin, U1 20 mm to the right, one pad per net; default routing is two straight tracks."""
    p, n = pn
    layers = layers or {}
    p_segs = p_segs if p_segs is not None else [(0, 0, 20, 0)]
    n_segs = n_segs if n_segs is not None else [(0, n_start_y, 20 + n_end_dx, GAP)]

    def part(ref: str, at: tuple[float, float], pads: list[tuple[str, str, float, float, str]]) -> PartSpec:
        ox, oy = f(*at)
        out = [
            PadSpec(num, (f(at[0] + dx, at[1] + dy)[0] - ox, f(at[0] + dx, at[1] + dy)[1] - oy), net,
                    size=(0.2, 0.2), layers=(lay,))
            for num, net, dx, dy, lay in pads
        ]  # fmt: skip
        return PartSpec(ref, out, at=(ox, oy))

    spec = BoardSpec(
        parts=[
            part(
                "J1",
                (0, 0),
                [
                    ("1", p, 0, 0, layers.get("J1P", "F.Cu")),
                    ("2", n, 0, n_start_y, layers.get("J1N", "F.Cu")),
                ],
            ),
            part("U1", (20, 0), [("1", p, 0, 0, end_layer), ("2", n, n_end_dx, GAP, end_layer)]),
        ],  # fmt: skip
        tracks=[seg(*s, net=p, f=f) for s in p_segs]
        + [seg(*s, net=n, layer=n_layer, f=f) for s in n_segs]
        + (extra_tracks or []),
        vias=vias or [],
    )
    return spec


def checks(vs: list[Violation]) -> dict[str, Violation]:
    return {str(v.extra["check"]): v for v in vs}


def jog(run_mm: float, end: float = 20) -> list[tuple[float, float, float, float]]:
    """N detours 0.3 mm away from P for ``run_mm`` at x = 8: 0.3 + run + 0.3 mm uncoupled."""
    return [
        (0, GAP, 8, GAP),
        (8, GAP, 8, GAP + 0.3),
        (8, GAP + 0.3, 8 + run_mm, GAP + 0.3),
        (8 + run_mm, GAP + 0.3, 8 + run_mm, GAP),
        (8 + run_mm, GAP, end, GAP),
    ]


def test_registered_with_routed_needs() -> None:
    assert REGISTRY.get("DIFF-COUPLE").needs == frozenset({"tracks"})


def test_parallel_pair_is_clean_and_counts_three_checks() -> None:
    b = board().build()
    vs, ctx = run(RULE, b, intent=pair_intent())
    assert vs == [] and ctx.not_applicable_reason is None
    assert RULE.instance_counts(*b, pair_intent(), ctx, vs) == (3, 0)


@pytest.mark.parametrize(("run_mm", "fires"), [(2.4, False), (2.401, True), (2.399, False)])
def test_uncoupled_limit_is_strict(run_mm: float, fires: bool) -> None:
    vs, _ = run(
        RULE,
        board(n_segs=jog(run_mm)).build(),
        intent=pair_intent(),
        params={"max_skew_mm": 50.0, "max_uncoupled_mm": 3.0},
    )
    got = checks(vs)
    assert ("uncoupled" in got) is fires
    if fires:
        v = got["uncoupled"]
        assert (v.measured, v.limit, v.unit) == (nm(run_mm + 0.6), nm(3.0), "mm")
        assert v.discriminator == "USB_P/USB_N|uncoupled" and v.nets == ("USB_P", "USB_N")
        assert v.cost == pytest.approx((nm(run_mm + 0.6) - nm(3.0)) / nm(3.0))
        assert v.at == (nm(8), nm(GAP + 0.3))  # start of the longest stretch: the detour run


@pytest.mark.parametrize(("dx", "fires"), [(0.149, False), (0.15, False), (0.151, True)])
def test_skew_limit_is_strict(dx: float, fires: bool) -> None:
    vs, _ = run(RULE, board(n_end_dx=dx).build(), intent=pair_intent(), params={"max_skew_mm": 0.15})
    got = checks(vs)
    assert ("skew" in got) is fires and set(got) <= {"skew"}
    if fires:
        v = got["skew"]
        assert (v.measured, v.limit) == (nm(20 + dx) - nm(20), nm(0.15))
        assert v.extra["longer"] == "USB_N" and v.extra["shorter"] == "USB_P"


def test_intent_limits_replace_the_defaults() -> None:
    b = board(n_end_dx=0.3).build()
    assert checks(run(RULE, b, intent=pair_intent(max_skew_mm=0.3))[0]) == {}
    assert "skew" in checks(run(RULE, b, intent=pair_intent(max_skew_mm=0.29))[0])
    assert "skew" not in checks(run(RULE, b, intent=pair_intent(), params={"max_skew_mm": 0.3})[0])


def test_via_asymmetry_counts_the_difference() -> None:
    p_segs = [(0, 0, 10, 0)]
    spec = board(
        p_segs,
        [(5, GAP, 8, GAP), (0, GAP, 5, GAP), (8, GAP, 20, GAP)],
        layers={"J1N": "B.Cu"},
        end_layer="B.Cu",
        extra_tracks=[seg(10, 0, 20, 0, "USB_P", "B.Cu")],
        vias=[via(10, 0, "USB_P"), via(5, GAP, "USB_N"), via(8, GAP, "USB_N")],
    )
    # N runs B.Cu 0..5, F.Cu 5..8, B.Cu 8..20
    spec.tracks = [t for t in spec.tracks if t.net != "USB_N"] + [
        seg(0, GAP, 5, GAP, "USB_N", "B.Cu"),
        seg(5, GAP, 8, GAP, "USB_N", "F.Cu"),
        seg(8, GAP, 20, GAP, "USB_N", "B.Cu"),
    ]
    vs, _ = run(RULE, spec.build(), intent=pair_intent(), params=QUIET)
    v = checks(vs)["via_asym"]
    assert (v.measured, v.limit, v.unit, v.cost) == (1, 0, "count", 1.0)
    assert (v.extra["p_vias"], v.extra["n_vias"]) == (1, 2)


def test_fan_out_inside_the_escape_zone_is_not_counted() -> None:
    fan = [(0, 1.4, 1.0, GAP), (1.0, GAP, 20, GAP)]
    spec = board(n_segs=fan, n_start_y=1.4)
    assert run(RULE, spec.build(), intent=pair_intent(), params={"max_skew_mm": 1.0})[0] == []
    vs, _ = run(
        RULE,
        spec.build(),
        intent=pair_intent(),
        params={"escape_mm": 0.0, "max_uncoupled_mm": 1.0, "max_skew_mm": 1.0},
    )
    assert checks(vs)["uncoupled"].measured == nm(1.45)


def test_intent_gap_replaces_the_median_gap() -> None:
    wide = board(n_segs=[(0, 0.6, 20, 0.6)], n_start_y=0.6)
    wide.parts[1].pads[1].at = (0.0, 0.6)  # type: ignore[attr-defined]
    # the pair's own median gap is 0.4 mm, so it counts as coupled; an intent gap of 0.15 mm does not
    assert run(RULE, wide.build(), intent=pair_intent(), params=QUIET)[0] == []
    vs, _ = run(
        RULE,
        wide.build(),
        intent=pair_intent(gap_mm=0.15),
        params={"max_skew_mm": 50.0, "max_uncoupled_mm": 3.0},
    )
    assert checks(vs)["uncoupled"].measured == nm(20 - 3.0)


def test_pair_from_facts_candidates_and_unknowns() -> None:
    b = board().build()
    facts = facts_of(b[0], candidates=[("USB_P", "USB_N"), ("X_P", "X_N")])
    vs, ctx = run(RULE, b, facts=facts)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["DIFF-COUPLE:net_missing"]
    # intent and candidate for the same pair measure it once
    assert RULE.instance_counts(*b, pair_intent(), ctx, vs)[0] == 3


def test_not_applicable_without_pairs_and_unrouted_pair_is_unknown() -> None:
    vs, ctx = run(RULE, board().build())
    assert vs == [] and ctx.not_applicable_reason is not None
    spec = board(n_segs=[(0, GAP, 10, GAP)])
    vs, ctx = run(RULE, spec.build(), intent=pair_intent())
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["DIFF-COUPLE:unrouted"]


def test_proposed_pairs_are_ignored() -> None:
    intent = pair_intent()
    intent["diff_pairs"][0]["status"] = "proposed"
    assert run(RULE, board(n_end_dx=0.5).build(), intent=intent)[1].not_applicable_reason is not None


def test_connector_that_repeats_a_pin_ends_the_pair_on_its_nearest_pad() -> None:
    """Pads A and B of the connector both carry each net (a reversible plug); the extra copper to the second
    pad is not part of the measured route and does not make the pair skewed."""
    spec = board(p_segs=[(0, 0, 20, 0)], n_segs=[(0, GAP, 20, GAP)])
    spec.parts[0].pads += [
        PadSpec("3", (0.0, -3.0), "USB_P", size=(0.2, 0.2)),
        PadSpec("4", (0.0, 3.0), "USB_N", size=(0.2, 0.2)),
    ]
    spec.tracks += [trk(0, 0, 0, -3, net="USB_P"), trk(0, GAP, 0, 3, net="USB_N")]
    vs, ctx = run(RULE, spec.build(), intent=pair_intent())
    assert vs == [] and ctx.unknowns == []


def test_pairs_ending_on_different_parts_are_unknown() -> None:
    spec = board()
    spec.parts.append(PartSpec("U2", [PadSpec("1", (0, 0), "USB_N", size=(0.2, 0.2))], at=(30, 0)))
    spec.tracks.append(trk(20, GAP, 30, 0, net="USB_N"))
    vs, ctx = run(RULE, spec.build(), intent=pair_intent())
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["DIFF-COUPLE:ends_mismatch"]


def chain_board(n_end_dx: float = 0.0) -> BoardSpec:
    def cap(ref: str, y: float, a: str, b: str) -> PartSpec:
        return PartSpec(
            ref,
            [PadSpec("1", (0, 0), a, size=(0.2, 0.2)), PadSpec("2", (0.6, 0), b, size=(0.2, 0.2))],
            at=(10, y),
        )

    return BoardSpec(
        parts=[
            PartSpec(
                "J1",
                [
                    PadSpec("1", (0, 0), "TXP", size=(0.2, 0.2)),
                    PadSpec("2", (0, GAP), "TXN", size=(0.2, 0.2)),
                ],
            ),
            cap("C1", 0, "TXP", "TXP_C"),
            cap("C2", GAP, "TXN", "TXN_C"),
            PartSpec(
                "U1",
                [
                    PadSpec("1", (0, 0), "TXP_C", size=(0.2, 0.2)),
                    PadSpec("2", (n_end_dx, GAP), "TXN_C", size=(0.2, 0.2)),
                ],
                at=(20, 0),
            ),
        ],
        tracks=[
            trk(0, 0, 10, 0, net="TXP"),
            trk(10.6, 0, 20, 0, net="TXP_C"),
            trk(0, GAP, 10, GAP, net="TXN"),
            trk(10.6, GAP, 20 + n_end_dx, GAP, net="TXN_C"),
        ],
    )


def test_series_chain_sums_both_nets() -> None:
    intent = pair_intent("TXP+TXP_C", "TXN+TXN_C")
    tight = {"max_skew_mm": 0.15}
    vs, ctx = run(RULE, chain_board().build(), intent=intent, params=tight)
    assert vs == [] and ctx.unknowns == []
    v = checks(run(RULE, chain_board(0.2).build(), intent=intent, params=tight)[0])["skew"]
    assert v.measured == nm(0.2) and v.discriminator == "TXP+TXP_C/TXN+TXN_C|skew"


# --------------------------------------------------------------------------- metamorphic and perturbation


TIGHT = {"max_skew_mm": 0.15, "max_uncoupled_mm": 3.0}


def key(vs: list[Violation]) -> list[tuple[Any, ...]]:
    return sorted((v.ids, v.discriminator, v.measured, v.limit, v.cost, v.nets) for v in vs)


def varied() -> BoardSpec:
    return board(n_segs=jog(3.5, 20.4), n_end_dx=0.4, vias=[])


def test_translation_mirror_and_name_swap_change_nothing() -> None:
    base = key(run(RULE, varied().build(), intent=pair_intent(), params=TIGHT)[0])
    assert {k[1].split("|")[1] for k in base} == {"uncoupled", "skew"}

    def shifted(x: float, y: float) -> tuple[float, float]:
        return (x + 1.234567, y - 7.654321)

    def mirrored(x: float, y: float) -> tuple[float, float]:
        return (-x, y)

    def turned(x: float, y: float) -> tuple[float, float]:
        return (-y, x)

    for f in (shifted, mirrored, turned):
        spec = board(n_segs=jog(3.5, 20.4), n_end_dx=0.4, f=f)
        assert key(run(RULE, spec.build(), intent=pair_intent(), params=TIGHT)[0]) == base
    swapped = run(RULE, varied().build(), intent=pair_intent("USB_N", "USB_P"), params=TIGHT)[0]
    assert sorted((v.measured, v.limit, v.cost) for v in swapped) == sorted((k[2], k[3], k[4]) for k in base)


def test_split_track_and_file_order_change_nothing() -> None:
    base = key(run(RULE, varied().build(), intent=pair_intent(), params=TIGHT)[0])
    spec = varied()
    t = next(t for t in spec.tracks if t.net == "USB_P")
    mid = (t.start[0] + t.end[0]) // 2
    spec.tracks.remove(t)
    spec.tracks += [
        Track(t.start, (mid, t.start[1]), t.width, t.layer, t.net),
        Track((mid, t.start[1]), t.end, t.width, t.layer, t.net),
    ]
    spec.tracks.reverse()
    assert key(run(RULE, spec.build(), intent=pair_intent(), params=TIGHT)[0]) == base


def test_unrelated_copper_far_away_changes_nothing() -> None:
    base = key(run(RULE, varied().build(), intent=pair_intent(), params=TIGHT)[0])
    spec = varied()
    spec.tracks.append(trk(100, 100, 130, 100, net="OTHER"))
    spec.parts.append(
        PartSpec("R9", [PadSpec("1", (0, 0), "OTHER"), PadSpec("2", (30, 0), "OTHER")], at=(100, 100))
    )
    assert key(run(RULE, spec.build(), intent=pair_intent(), params=TIGHT)[0]) == base


def test_sideways_jog_adds_its_length_to_the_uncoupled_run() -> None:
    clean = run(RULE, board().build(), intent=pair_intent(), params=QUIET)[0]
    assert clean == []
    spec = board(n_segs=jog(1.0))
    vs, _ = run(RULE, spec.build(), intent=pair_intent(), params={"max_uncoupled_mm": 0.5, "max_skew_mm": 50})
    assert checks(vs)["uncoupled"].measured == nm(1.6)


@given(
    st.lists(
        st.tuples(
            st.integers(0, 1), st.integers(-30, 30), st.integers(-30, 30), st.sampled_from([0, 90_000])
        ),
        min_size=1,
        max_size=5,
    )
)
def test_placement_moves_never_change_the_cost(moves: list[tuple[int, int, int, int]]) -> None:
    b = board(n_segs=jog(3.5)).build()
    ctx = RuleContext(RULE.id, 3.0, {}, facts=facts_of(b[0]))
    state = RULE.prepare(*b, pair_intent(), ctx)
    for row, x, y, rot in moves:
        mv = Move((row,), (x * 1_000_000,), (y * 1_000_000,), (rot,), (0,))
        d = RULE.delta_cost(state, mv)
        assert (d.hard_count, d.hard_magnitude, d.soft) == (0, 0, 0.0)
        state = RULE.apply(state, mv)


def test_hint_and_fix_read_only_the_violation() -> None:
    vs, _ = run(RULE, varied().build(), intent=pair_intent(), params=TIGHT)
    for v in vs:
        assert "USB_P/USB_N" in RULE.hint(v)
        expected = {"skew": "add_tuning", "via_asym": "add_via"}.get(str(v.extra["check"]), "reroute_hint")
        assert RULE.fix_actions(v)[0].tool == expected


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    b = (res.static, res.placement, res.routing)
    nets = [n.name for n in res.static.nets]
    cands = [(a, c) for a in nets for c in nets if a.endswith("+") and c == a[:-1] + "-"]
    facts = facts_of(res.static, candidates=cands)
    first, _ = run(RULE, b, facts=facts)
    second, _ = run(RULE, b, facts=facts)
    assert first == second


def test_chain_item_accepts_net_names_that_contain_a_plus() -> None:
    from copperlint.rules.builtin.diff_couple import split_chain

    nets = frozenset({"Net-(R1-Pad1)", "/IN2+", "/IN2-", "A", "B", "A+B"})
    assert split_chain("Net-(R1-Pad1)+/IN2+", nets) == ["Net-(R1-Pad1)", "/IN2+"]
    assert split_chain("/IN2++Net-(R1-Pad1)", nets) == ["/IN2+", "Net-(R1-Pad1)"]
    assert split_chain("A+B", nets) == ["A+B"]  # the whole text is a net
    assert split_chain("A+/IN2+", nets) == ["A", "/IN2+"]
    assert split_chain("A+missing", nets) == ["A+missing"]  # not a chain: every part must be a net
    assert split_chain("/IN2+", nets) == ["/IN2+"]
