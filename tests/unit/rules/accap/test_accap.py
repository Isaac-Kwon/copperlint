"""ACCAP-POS and ACCAP-SYM: capacitor position, value window, package, and twin placement."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, facts_of, finish, run
from perturb import check_invariants
from perturb import run as perturb_run
from soft_board_builder import check_deltas, move_of

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.accap_pos import AccapPos
from copperlint.rules.builtin.accap_sym import AccapSym
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

POS, SYM = AccapPos(), AccapSym()
ROLES = {"U1": "ic", "J1": "connector", "C1": "passive", "C2": "passive"}
P, N = "PCIE_TX_P", "PCIE_TX_N"
PROV = {"by": "human"}


def board(
    c1: tuple[float, float] = (3.0, 0.0),
    c2: tuple[float, float] = (3.0, 1.0),
    c2_rot: int = 0,
    c2_bottom: bool = False,
    single: bool = False,
) -> Any:
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), P), PadSpec("2", (0, 1), N)], at=(0, 0)),
        PartSpec("C1", [PadSpec("1", (0, 0), P), PadSpec("2", (1, 0), "TXC_P")], at=c1),
        PartSpec("J1", [PadSpec("1", (0, 0), "TXC_P"), PadSpec("2", (0, 1), "TXC_N")], at=(40, 0)),
    ]
    if single:
        parts[2] = PartSpec("J1", [PadSpec("1", (0, 0), "TXC_P"), PadSpec("2", (0, 1), N)], at=(40, 0))
    else:
        parts.insert(
            2,
            PartSpec(
                "C2",
                [PadSpec("1", (0, 0), N), PadSpec("2", (1, 0), "TXC_N")],
                at=c2,
                rot_deg=c2_rot,
                bottom=c2_bottom,
            ),
        )
    return finish(BoardSpec(parts=parts))


def facts(b: Any, values: dict[str, str] | None = None, pkg: dict[str, str] | None = None) -> dict[str, Any]:
    f = facts_of(b[0], ROLES)
    for c in f["components"]:
        c["value"] = (values or {}).get(c["ref"], "100n")
        c["package_class"] = (pkg or {}).get(c["ref"], "chip_0402")
    return f


def intent(**more: Any) -> dict[str, Any]:
    return {
        "diff_pairs": [{"id": "d1", "status": "approved", "provenance": PROV, "p": P, "n": N}],
        **more,
    }


def go(rule: Any, b: Any, it: Any = None, params: Any = None, **kw: Any) -> Any:
    return run(rule, b, facts=facts(b, **kw), intent=intent() if it is None else it, params=params)


def probs(vs: Any) -> list[str]:
    return sorted(v.extra["problem"] for v in vs)


def test_registered() -> None:
    assert REGISTRY.get("ACCAP-POS").tier == "SOFT" and REGISTRY.get("ACCAP-SYM").tier == "SOFT"


# ------------------------------------------------------------------ POS


@pytest.mark.parametrize(("x", "fires"), [(9.999, False), (10.0, False), (10.001, True)])
def test_position_limit_is_inclusive(x: float, fires: bool) -> None:
    # U1 pad 1 at the origin; C1 pad 1 sits x mm away on the same line; J1 is 30 mm further, out of reach
    b = board(c1=(x, 0.0), c2=(x, 1.0))
    vs, _ = go(POS, b, params={"max_dist_mm": 10.0})
    assert bool(vs) is fires


def test_a_cap_beside_the_far_end_is_fine() -> None:
    b = board(c1=(38.0, 0.0), c2=(38.0, 1.0))  # beside the connector instead
    assert go(POS, b)[0] == []


def test_a_cap_in_the_middle_of_the_line_fires() -> None:
    vs, _ = go(POS, board(c1=(20.0, 0.0), c2=(20.0, 1.0)))
    assert probs(vs) == ["position", "position"]
    v = vs[0]
    assert v.unit == "mm" and v.limit == 10_000_000 and v.measured == 19_000_000
    assert "move it to the transmit end" in POS.hint(v) and POS.fix_actions(v)[0].tool == "place_adjacent"


def test_pairs_need_a_fast_name_a_class_or_a_serdes_name() -> None:
    assert go(POS, board())[1].not_applicable_reason is None
    # analog-marked nets are never judged
    analog = intent(
        net_classes=[{"id": "a", "status": "approved", "provenance": PROV, "nets": [P], "kind": "analog"}]
    )
    assert go(POS, board(), analog)[1].not_applicable_reason
    assert go(POS, board(), {})[1].not_applicable_reason  # no pair declared, no candidates


def test_value_window_and_package_checks_are_off_until_limited() -> None:
    b = board()
    assert go(POS, b, values={"C1": "10n", "C2": "10n"}, pkg={"C1": "chip_0805"})[0] == []
    vs, _ = go(
        POS, b, values={"C1": "10n", "C2": "220n"}, pkg={"C1": "chip_0805"},
        params={"min_cap_nf": 176.0, "max_cap_nf": 265.0, "max_package": "0402"},
    )  # fmt: skip
    assert probs(vs) == ["package", "value"]
    value = next(v for v in vs if v.extra["problem"] == "value")
    assert value.measured == 10_000 and value.limit == 176_000 and value.unit == "none"
    assert (
        go(POS, b, params={"min_cap_nf": 176.0, "max_cap_nf": 265.0}, values={"C1": "220n", "C2": "220n"})[0]
        == []
    )


def test_unreadable_value_is_unknown_not_clean() -> None:
    vs, ctx = go(POS, board(), params={"min_cap_nf": 1.0}, values={"C1": "DNP"})
    assert any(u.kind == "ACCAP-POS:value_unknown" for u in ctx.unknowns)


def test_instance_limit_names_its_source() -> None:
    lim = {
        "id": "L1",
        "rule": "ACCAP-POS",
        "param": "max_dist_mm",
        "value": 2.0,
        "on": {"net": P},
        "provenance": PROV,
        "status": "approved",
    }
    vs, _ = go(POS, board(), intent(limits=[lim]))
    assert len(vs) == 1 and source(vs[0])["entry"] == "limits/L1" and vs[0].limit == 2_000_000


def test_pos_deltas_equal_full_evaluation() -> None:
    b = board(c1=(20.0, 0.0), c2=(20.0, 1.0))
    static, pl, _ = b
    rows = {fp.ref: i for i, fp in enumerate(static.footprints)}
    moves = [move_of(pl, rows["C1"], x=2_000_000), move_of(pl, rows["C2"], x=30_000_000, y=5_000_000)]
    check_deltas(POS, static, pl, moves, intent=intent(), facts=facts(b))


# ------------------------------------------------------------------ SYM


def test_twin_caps_are_clean() -> None:
    assert go(SYM, board())[0] == []


def test_missing_mate() -> None:
    (v,) = go(SYM, board(single=True))[0]
    assert v.extra["problem"] == "missing" and v.unit == "count" and "no series capacitor" in SYM.hint(v)


def test_value_and_package_mismatch() -> None:
    vs, _ = go(SYM, board(), values={"C1": "100n", "C2": "220n"}, pkg={"C2": "chip_0603"})
    assert probs(vs) == ["package", "value"]


def test_side_and_orientation_mismatch() -> None:
    vs, _ = go(SYM, board(c2_bottom=True, c2_rot=90))
    assert probs(vs) == ["orientation", "side"]
    assert SYM.fix_actions(next(v for v in vs if v.extra["problem"] == "side"))[0].tool == "flip"
    assert SYM.fix_actions(next(v for v in vs if v.extra["problem"] == "orientation"))[0].tool == "rotate"
    assert go(SYM, board(c2_rot=180))[0] == []  # same orientation modulo 180
    assert go(SYM, board(c2_rot=90), params={"check_orientation": 0})[0] == []


@pytest.mark.parametrize(("dx", "fires"), [(1.999, False), (2.0, False), (2.001, True)])
def test_distance_asymmetry_limit(dx: float, fires: bool) -> None:
    vs, _ = go(SYM, board(c1=(3.0, 0.0), c2=(3.0 + dx, 1.0)))
    assert [v.extra["problem"] for v in vs] == (["distance"] if fires else [])


def test_distance_limit_instance_override() -> None:
    lim = {
        "id": "L1",
        "rule": "ACCAP-SYM",
        "param": "max_asym_mm",
        "value": 0.5,
        "on": {"net": P},
        "provenance": PROV,
        "status": "approved",
    }
    assert len(go(SYM, board(c2=(4.0, 1.0)), intent(limits=[lim]))[0]) == 1
    assert go(SYM, board(c2=(4.0, 1.0)))[0] == []


def test_sym_deltas_equal_full_evaluation() -> None:
    b = board()
    static, pl, _ = b
    rows = {fp.ref: i for i, fp in enumerate(static.footprints)}
    moves = [
        move_of(pl, rows["C2"], x=9_000_000, rot=90_000),
        move_of(pl, rows["C2"], side=1),
        move_of(pl, rows["U1"], x=-3_000_000),
    ]
    check_deltas(SYM, static, pl, moves, intent=intent(), facts=facts(b))


@settings(max_examples=30, suppress_health_check=[HealthCheck.too_slow], deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(["C1", "C2", "U1"]),
            st.integers(-30, 30),
            st.integers(-10, 10),
            st.sampled_from([0, 90_000, 180_000]),
        ),
        min_size=1,
        max_size=6,
    )
)
def test_random_moves_keep_deltas_exact(seq: list[tuple[str, int, int, int]]) -> None:
    b = board()
    static, pl, _ = b
    rows = {fp.ref: i for i, fp in enumerate(static.footprints)}
    moves = [move_of(pl, rows[r], x=x * 1_000_000, y=y * 1_000_000, rot=rot) for r, x, y, rot in seq]
    for rule in (POS, SYM):
        check_deltas(rule, static, pl, moves, intent=intent(), facts=facts(b))


def test_metamorphic_translation_rename_local() -> None:
    from copperlint.intent.facts import extract_facts

    def provider(static: Any, pl: Any, routing: Any, it: Any) -> Any:
        return extract_facts(static, routing, it, {})

    b = board(c1=(20.0, 0.0), c2=(20.0, 1.0), c2_rot=90)
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    for rule in (POS, SYM):
        kw = {"intent_doc": intent(), "facts_provider": provider}
        base = perturb_run(b, ruleset, **kw)
        assert base["ruleset"]["rules"][rule.id]["status"] == "ran"
        assert [v for v in base["violations"] if v["rule"] == rule.id]
        assert check_invariants(b, ruleset, rule, **kw) == []
