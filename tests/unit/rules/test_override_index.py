"""The override index: what is indexed, what is refused and why, the embedded fields."""

from __future__ import annotations

from typing import Any

import pytest
from limits_support import SynRule, board, limit_entry

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.intent.evidence import part_fingerprint
from copperlint.rules.base import InstanceKey
from copperlint.rules.params import build_override_index, pair_key, part_key, pin_key
from copperlint.rules.registry import REGISTRY

B = board()
RULE = SynRule()
U1, C1 = B.fp("U1"), B.fp("C1")


def index(entries: list[dict[str, Any]], **sections: Any) -> Any:
    return build_override_index(B.static, {"limits": entries, **sections}, [RULE])  # type: ignore[list-item]


def kinds(idx: Any) -> list[str]:
    return sorted(u.kind for u in idx.issues)


def test_pin_by_function_expands_to_every_pad_and_by_number_to_one() -> None:
    by_function = index([limit_entry("F", "max_mm", 2.0, {"pin": "U1.VIN"})])
    assert [o.key for o in by_function.rows] == [pin_key(U1, i) for i in range(3)]
    assert [o.key.value.rsplit("#", 1)[1] for o in by_function.rows] == ["1", "2", "3"]
    by_number = index([limit_entry("N", "max_mm", 2.0, {"pin": "U1.2"})])
    assert [o.key for o in by_number.rows] == [pin_key(U1, 1)]


@pytest.mark.parametrize(
    ("entry", "kind", "text"),
    [
        (limit_entry("A", "nope", 1.0, {"part": "U1"}), "override_invalid", "no parameter"),
        (limit_entry("A", "max_mm", 1.0, {"net": "GND"}), "override_invalid", "takes no net selector"),
        (limit_entry("A", "board_only", 1.0, {"part": "U1"}), "override_invalid", "takes no"),
        (limit_entry("A", "max_mm", "far", {"part": "U1"}), "override_invalid", "expected a number"),
        (limit_entry("A", "max_mm", 1.0, {"part": "ZZ9"}), "override_invalid", "ZZ9"),
        (limit_entry("A", "max_mm", 1.0, {"pin": "U1.99"}), "override_invalid", "no pin 99"),
        (limit_entry("A", "max_mm", 1.0, {"net": "NOPE"}), "override_invalid", "no net"),
        (limit_entry("A", "max_mm", 1.0, {"part": "U1", "net": "GND"}), "override_invalid", "exactly one"),
        (limit_entry("A", "exempt", True, {"part": "U1"}), None, ""),
        (
            limit_entry("A", "max_mm", 1.0, {"part": "U1"}, rule="NO-SUCH-RULE"),
            "override_inactive",
            "not impl",
        ),
    ],
)
def test_invalid_overrides_are_unknowns_and_not_applied(
    entry: dict[str, Any], kind: str | None, text: str
) -> None:
    idx = index([entry])
    if kind is None:
        assert len(idx.rows) == 1 and idx.issues == ()
        return
    assert kinds(idx) == [kind] and text in idx.issues[0].detail
    assert idx.rows == () and dict(idx.table) == {}


def test_conflicting_values_keep_both_and_say_so() -> None:
    idx = index(
        [
            limit_entry("A", "max_mm", 2.0, {"part": "U1"}),
            limit_entry("B", "max_mm", 3.0, {"part": "U1"}),
            limit_entry("C", "max_mm", 3.0, {"part": "C1"}),
            limit_entry("D", "max_mm", 3.0, {"part": "C1"}),  # same value: no conflict
        ]
    )
    assert kinds(idx) == ["override_conflict"] and "limits/A=2.0" in idx.issues[0].detail
    assert len(idx.table[("SYN-LIM", "max_mm", part_key(U1))]) == 2


def test_proposed_entries_are_not_indexed() -> None:
    assert index([limit_entry("A", "max_mm", 1.0, {"part": "U1"}, status="proposed")]).rows == ()


def test_rows_are_sorted_and_independent_of_entry_order() -> None:
    entries = [
        limit_entry("B", "max_mm", 2.0, {"part": "C1"}),
        limit_entry("A", "max_mm", 2.0, {"pin": "U1.VIN"}),
    ]
    a, b = index(entries), index(entries[::-1])
    assert a.rows == b.rows and list(a.table) == list(b.table)
    assert [o.row_id() for o in a.rows] == sorted(o.row_id() for o in a.rows)


def test_a_pair_key_ignores_the_order_of_its_ends() -> None:
    one = index([limit_entry("A", "max_mm", 1.0, {"pair": ["U1", "C1"]})])
    assert one.rows == () and kinds(one) == ["override_invalid"]  # max_mm takes no pair key
    k1 = pair_key(part_key(U1), part_key(C1))
    assert k1 == pair_key(part_key(C1), part_key(U1))
    assert isinstance(k1, InstanceKey) and k1.kind == "pair"


def test_stale_binding_is_marked_and_not_applied() -> None:
    fresh = {"parts": {U1.key: part_fingerprint(U1)}}
    wrong = {"parts": {U1.key: "sha256:" + "0" * 64}}
    ok = index([{**limit_entry("A", "max_mm", 1.0, {"part": "U1"}), "bound": fresh}])
    assert [o.stale for o in ok.rows] == [False] and ok.issues == ()
    bad = index([{**limit_entry("A", "max_mm", 1.0, {"part": "U1"}), "bound": wrong}])
    assert [o.stale for o in bad.rows] == [True] and kinds(bad) == ["override_stale"]
    gone = index(
        [
            {
                **limit_entry("A", "max_mm", 1.0, {"part": "U1"}),
                "bound": {"parts": {"/none": wrong["parts"][U1.key]}},
            }
        ]
    )
    assert [o.stale for o in gone.rows] == [True]


# ----------------------------------------------------------------- embedded fields (the migration table)


def embedded(intent: dict[str, Any]) -> Any:
    rules = [REGISTRY.get(r) for r in ("PROX-DECAP", "PROX-CRIT", "LOOP-AREA", "HARD-ANCHOR", "HARD-OVERLAP")]
    return build_override_index(B.static, intent, rules)


def test_proximity_rule_params_become_pair_and_part_values() -> None:
    prov = {"by": "human"}
    idx = embedded(
        {
            "proximity_rules": [
                {
                    "id": "P1",
                    "rule": "PROX-DECAP",
                    "component": "C1",
                    "status": "approved",
                    "provenance": prov,
                    "target": {"ref": "U1", "pin": "VIN"},
                    "params": {"max_distance_mm": 1.5, "epsilon": 0.1},
                },
                {
                    "id": "P2",
                    "rule": "PROX-DECAP",
                    "component": "C2",
                    "status": "approved",
                    "provenance": prov,
                    "params": {"max_distance_mm": 2.5},
                },
                {
                    "id": "P3",
                    "rule": "PROX-DECAP",
                    "component": "C2",
                    "status": "proposed",
                    "provenance": prov,
                    "params": {"max_distance_mm": 0.5},
                },
            ]
        }
    )
    assert idx.issues == ()  # epsilon takes no instance key and stays with the rule
    rows = {(o.entry, o.key.text()): o.value for o in idx.rows}
    c1, u1, c2 = (B.fp(r).key for r in ("C1", "U1", "C2"))
    assert rows == {
        ("proximity_rules/P1", f"pair:{'|'.join(sorted([c1, f'{u1}#1']))}"): 1.5,
        ("proximity_rules/P2", f"part:{c2}"): 2.5,
    }


def test_hot_loop_anchor_and_exclusion_rows() -> None:
    prov = {"by": "human"}
    idx = embedded(
        {
            "hot_loops": [
                {
                    "id": "HL",
                    "pins": ["U1.1", "C1.1", "C1.2"],
                    "status": "approved",
                    "provenance": prov,
                    "params": {"max_area_mm2": 12.0, "mode": "placement"},
                }
            ],
            "anchors": [
                {
                    "id": "AN",
                    "component": "C1",
                    "at_mm": [1, 1],
                    "tolerance_mm": 0.2,
                    "status": "approved",
                    "provenance": prov,
                }
            ],
        }
    )
    got = {(o.rule, o.param, o.key.text()): (o.entry, o.value) for o in idx.rows}
    assert got == {
        ("LOOP-AREA", "max_area_mm2", "group:hot_loops/HL"): ("hot_loops/HL", 12.0),
        ("LOOP-AREA", "mode", "group:hot_loops/HL"): ("hot_loops/HL", "placement"),
        ("HARD-ANCHOR", "tolerance_mm", f"part:{C1.key}"): ("anchors/AN", 0.2),
    }


def test_a_bad_embedded_value_is_an_unknown_not_a_crash() -> None:
    idx = embedded(
        {
            "hot_loops": [
                {
                    "id": "HL",
                    "pins": ["U1.1", "C1.1", "C1.2"],
                    "status": "approved",
                    "provenance": {"by": "human"},
                    "params": {"mode": "sideways"},
                }
            ]
        }
    )
    assert kinds(idx) == ["override_invalid"] and idx.rows == ()


def test_baseline_without_an_entry_is_the_value_a_citation_must_beat() -> None:
    from copperlint.rules.params import baseline_without

    idx = index(
        [limit_entry("A", "max_mm", 1.0, {"part": "U1"}), limit_entry("B", "max_mm", 2.0, {"part": "U1"})]
    )
    keys = (part_key(U1),)
    rule: Any = RULE
    assert baseline_without(rule, "max_mm", keys, idx, {}, "limits/A").value == 2.0
    assert baseline_without(rule, "max_mm", keys, idx, {}, "nope").value == 1.0
    assert baseline_without(rule, "max_mm", keys, idx, {}, "limits/A").layer == "instance"


def test_group_pair_and_net_fields_become_instance_values() -> None:
    prov = {"by": "human"}
    rules = [
        REGISTRY.get(r)
        for r in (
            "TIMING-PROXY", "TIMING-PROXY-MAX", "TIMING-LEN", "DIFF-COUPLE", "THERM-SEP",
            "NOISE-IR", "CURRENT-WIDTH",
        )
    ]  # fmt: skip
    common = {"status": "approved", "provenance": prov}
    idx = build_override_index(
        B.static,
        {
            "matched_groups": [
                {"id": "G1", "nets": ["A", "B"], "max_skew_mm": 0.5, "max_length_mm": 30.0, **common}
            ],
            "diff_pairs": [
                {"id": "D1", "p": "P", "n": "N", "max_skew_mm": 0.1, "max_uncoupled_mm": 2.0, **common}
            ],
            "thermal_pairs": [
                {"id": "T1", "source": "U1", "sensitive": "C1", "min_distance_mm": 7.0, **common}
            ],
            "net_classes": [
                {"id": "NC", "nets": ["+3V3"], "max_ir_drop_mv": 20.0, "max_current_a": 2.0, **common}
            ],
        },
        rules,
    )
    got = {(o.rule, o.param, o.key.text()): (o.entry, o.value) for o in idx.rows}
    mg = "group:matched_groups/G1"
    u1, c1 = B.fp("U1").key, B.fp("C1").key
    assert got[("TIMING-PROXY", "max_skew_mm", mg)] == ("matched_groups/G1", 0.5)
    assert got[("TIMING-LEN", "max_skew_mm", mg)] == ("matched_groups/G1", 0.5)
    assert got[("TIMING-PROXY-MAX", "max_length_mm", mg)] == (
        "matched_groups/G1",
        30.0,
    )
    assert got[("TIMING-LEN", "max_length_mm", mg)] == ("matched_groups/G1", 30.0)
    assert got[("DIFF-COUPLE", "max_skew_mm", "group:diff_pairs/D1")] == ("diff_pairs/D1", 0.1)
    assert got[("DIFF-COUPLE", "max_uncoupled_mm", "group:diff_pairs/D1")] == ("diff_pairs/D1", 2.0)
    assert got[("THERM-SEP", "min_distance_mm", f"pair:{'|'.join(sorted([u1, c1]))}")] == (
        "thermal_pairs/T1",
        7.0,
    )
    assert got[("NOISE-IR", "max_ir_drop_mv", "net:+3V3")] == ("net_classes/NC", 20.0)
    assert got[("CURRENT-WIDTH", "max_current_a", "net:+3V3")] == ("net_classes/NC", 2.0)
