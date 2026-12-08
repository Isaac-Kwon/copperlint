"""Validity aggregation and sampling on synthetic report violations."""

from __future__ import annotations

from typing import Any

from copperlint.tools import validity as V


def _v(rule: str, vid: str, ids: tuple[str, ...] = ("a", "b")) -> dict[str, Any]:
    return {"rule": rule, "id": vid, "ids": list(ids)}


BOARDS = {
    "alpha": [_v("SIDE", f"S{i}") for i in range(5)] + [_v("HPWL", "H", ())],
    "beta": [_v("SIDE", "S9"), _v("CROSS", "C1")],
    "gamma": [],
}


def test_aggregate_counts_instances_boards_and_aggregates() -> None:
    st = V.aggregate(BOARDS)
    side = st["SIDE"]
    assert (side.boards_total, side.boards_fired, side.instances) == (3, 2, 6)
    assert dict(side.per_board) == {"alpha": 5, "beta": 1}
    hp = st["HPWL"]
    assert (hp.boards_fired, hp.instances, hp.aggregates) == (0, 0, 1)
    assert st["HARD-ANCHOR"].instances == 0


def test_sample_is_deterministic_and_spreads_over_boards() -> None:
    a = V.sample(BOARDS, "SIDE", k=3)
    assert a == V.sample(BOARDS, "SIDE", k=3)
    assert [b for b, _ in a].count("beta") == 1  # round robin: beta is not starved by alpha
    assert len({v["id"] for _, v in a}) == 3


def test_sample_caps_and_skips_aggregates() -> None:
    assert len(V.sample(BOARDS, "SIDE", k=100)) == 6
    assert V.sample(BOARDS, "HPWL") == []


def test_sample_changes_with_seed_only() -> None:
    many = {"x": [_v("CROSS", f"C{i}") for i in range(40)]}
    assert V.sample(many, "CROSS", 4, "s1") != V.sample(many, "CROSS", 4, "s2")


def test_fp_rate() -> None:
    assert V.fp_rate(0, 0, 0) == (None, None)
    rule_only, with_input = V.fp_rate(2, 2, 4)
    assert rule_only == 0.5
    assert with_input == 6 / 8
    assert V.fp_rate(0, 0, 3) == (None, 1.0)


def test_holdout_line_has_only_pooled_counts() -> None:
    line = V.holdout_line({"secret-board": [_v("SIDE", "S1"), _v("SIDE", "S2")], "other": []})
    assert "secret-board" not in line and "other" not in line
    assert "2 boards" in line and "SIDE 2" in line


def test_default_rules_are_every_implemented_rule() -> None:
    names = V.implemented_rules()
    assert "HARD-OVERLAP" in names and "RET-PATH" in names and "VIA-IN-PAD" in names
    assert set(V.implemented_rules("routing")) < set(names)
    assert set(V.aggregate(BOARDS)) == set(names)


def test_instance_counts_give_fired_over_checked() -> None:
    by_rule = {
        "alpha": {"SIDE": {"count": 5, "cost": 1.0, "instances_checked": 40, "instances_fired": 5}},
        "beta": {"SIDE": {"count": 1, "cost": 0.1, "instances_checked": 10, "instances_fired": 1}},
    }
    st = V.aggregate(BOARDS, ["SIDE", "CROSS"], by_rule)
    assert st["SIDE"].fired_over_checked == "6 / 50"
    assert st["CROSS"].fired_over_checked == "n/a"
