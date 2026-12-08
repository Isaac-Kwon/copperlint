"""Intent linter findings for constraints entries: fields, names, duplicates of named rules, redundancy."""

from __future__ import annotations

from typing import Any

import pytest
from intent_support import MM, SYM, board, clone, doc, entry, fake_rules

from copperlint.intent.entries import Finding
from copperlint.intent.lint import CheckContext, check, has_errors
from copperlint.intent.merge import merge_proposal

STATIC, PLACEMENT = board()
SQUARE = [[0, 0], [5, 0], [5, 5], [0, 5]]


def ctx(**kw: Any) -> CheckContext:
    base: dict[str, Any] = {"static": STATIC, "placement": PLACEMENT, "rules": fake_rules()}
    base.update(kw)
    return CheckContext(**base)


def con(kind: str, id_: str = "K1", status: str = "proposed", **fields: Any) -> dict[str, Any]:
    return entry(id_, status, "human", kind=kind, purpose="test", **fields)


def with_cons(*entries: dict[str, Any], **sections: Any) -> dict[str, Any]:
    d = doc()
    d["constraints"] = list(entries)
    d.update(sections)
    return d


def codes(findings: list[Finding], severity: str | None = None) -> list[str]:
    return sorted(f.code for f in findings if severity in (None, f.severity))


def only(d: dict[str, Any], **kw: Any) -> list[Finding]:
    return [f for f in check(d, ctx(**kw)) if f.code != "priorities-missing"]


GOOD = [
    con("CON-DIST", "K_DIST", a="U_MCU.1", b="R_ONE", max_mm=5),
    con("CON-REGION", "K_REG", components=["R_ONE", "*"], mode="keep_out", polygon_mm=SQUARE),
    con(
        "CON-REGION",
        "K_REG2",
        components=["R_ONE"],
        mode="keep_out",
        frame="part",
        relative_to="U_MCU",
        polygon_mm=SQUARE,
    ),
    con("CON-SIDE", "K_SIDE", components=["R_ONE"], same_side_as="U_MCU"),
    con("CON-ORIENT", "K_OR1", components=["R_ONE"], allowed_rot_deg=[0, 90]),
    con("CON-ORIENT", "K_OR2", components=["R_ONE"], relative_to="U_MCU", delta_deg=[0]),
    con("CON-SPREAD", "K_SPREAD", components=["R_ONE", "J_IN"], max_extent_mm=10),
    con("CON-NET-LEN", "K_LEN1", net="SIG", max_length_mm=30),
    con("CON-NET-LEN", "K_LEN2", **{"from": "U_MCU.1", "to": "J_IN.1"}, max_length_mm=30),
    con("CON-NET-VIAS", "K_VIAS", net="SIG", max_vias=1),
]


def test_clean_entries_have_no_findings_with_and_without_a_board() -> None:
    assert only(with_cons(*GOOD)) == []
    assert [f for f in check(with_cons(*GOOD), CheckContext()) if f.code != "priorities-missing"] == []


@pytest.mark.parametrize(
    ("entry_", "path"),
    [
        (con("CON-DIST", a="U_MCU", b="R_ONE", max_mm=5, max_extent_mm=3), ".max_extent_mm"),
        (con("CON-DIST", a="U_MCU", b="R_ONE", max_mm=5, min_mm=6), ".min_mm"),
        (con("CON-DIST", a="U_MCU.1", b="U_MCU.2", max_mm=5), ".b"),
        (
            con("CON-REGION", components=["R_ONE"], mode="keep_in", frame="part", polygon_mm=SQUARE),
            ".relative_to",
        ),
        (
            con("CON-REGION", components=["R_ONE"], mode="keep_in", relative_to="U_MCU", polygon_mm=SQUARE),
            ".relative_to",
        ),
        (
            con(
                "CON-REGION",
                components=["R_ONE"],
                mode="keep_in",
                polygon_mm=[[0, 0], [5, 5], [5, 0], [0, 5]],
            ),
            ".polygon_mm",
        ),
        (
            con("CON-REGION", components=["R_ONE"], mode="keep_in", polygon_mm=[[0, 0], [1, 1], [2, 2]]),
            ".polygon_mm",
        ),
        (con("CON-SIDE", components=["R_ONE"], side="top", same_side_as="U_MCU"), ""),
        (
            con("CON-ORIENT", components=["R_ONE"], allowed_rot_deg=[0], relative_to="U_MCU", delta_deg=[0]),
            "",
        ),
        (con("CON-SPREAD", components=["*", "R_ONE"], max_extent_mm=3), ".components"),
        (con("CON-SPREAD", components=["R_ONE", "R_ONE"], max_extent_mm=3), ".components"),
        (con("CON-NET-LEN", **{"from": "U_MCU.1", "to": "U_MCU.2"}, max_length_mm=3), ""),
        (con("CON-NET-LEN", net="VCC", **{"from": "U_MCU.2", "to": "C_DEC.2"}, max_length_mm=3), ".net"),
        (con("CON-NET-VIAS", net="SIG", max_vias=1, max_mm=3), ".max_mm"),
    ],
)
def test_field_errors(entry_: dict[str, Any], path: str) -> None:
    fs = [f for f in only(with_cons(entry_)) if f.code == "constraint-field"]
    assert len(fs) == 1 and fs[0].severity == "error", codes(only(with_cons(entry_)))
    assert fs[0].path == f"constraints[0]{path}" and fs[0].entry == "constraints/K1"


def test_unresolved_names_pins_and_nets_are_reported_like_the_other_sections() -> None:
    bad = [
        con("CON-DIST", "A", a="NOPE", b="R_ONE", max_mm=5),
        con("CON-DIST", "B", a="U_MCU.99", b="R_ONE", max_mm=5),
        con("CON-REGION", "C", components=["NOPE"], mode="keep_out", polygon_mm=SQUARE),
        con("CON-ORIENT", "D", components=["R_ONE"], relative_to="NOPE", delta_deg=[0]),
        con("CON-NET-LEN", "E", net="NOPE_NET", max_length_mm=3),
        con("CON-NET-LEN", "F", **{"from": "U_MCU.1", "to": "NOPE.1"}, max_length_mm=3),
        con("CON-NET-VIAS", "G", net="NOPE_NET", max_vias=1),
        con("CON-SIDE", "H", components=["R_ONE"], same_side_as="NOPE"),
    ]
    got = {(f.entry, f.code) for f in only(with_cons(*bad))}
    assert got == {
        ("constraints/A", "unknown-name"),
        ("constraints/B", "unknown-pin"),
        ("constraints/C", "unknown-name"),
        ("constraints/D", "unknown-name"),
        ("constraints/E", "unknown-net"),
        ("constraints/F", "unknown-name"),
        ("constraints/G", "unknown-net"),
        ("constraints/H", "unknown-name"),
    }
    # an approved entry is an error, a proposed one a warning
    approved = {f.entry: f.severity for f in only(with_cons(*[{**e, "status": "approved"} for e in bad[:1]]))}
    assert approved == {"constraints/A": "error"}
    assert {f.severity for f in only(with_cons(*bad[:1]))} == {"warning"}


def test_wildcard_is_not_a_name() -> None:
    assert only(with_cons(con("CON-SIDE", components=["*"], side="bottom"))) == []


# --------------------------------------------------------------------------- duplicates


def dup(d: dict[str, Any], **kw: Any) -> list[Finding]:
    return [f for f in only(d, **kw) if f.code == "primitive-duplicates-rule"]


def approved(e: dict[str, Any]) -> dict[str, Any]:
    return {**e, "status": "approved", "provenance": {"by": "human"}}


def test_dist_on_a_pair_of_an_approved_proximity_rule() -> None:
    d = with_cons(con("CON-DIST", a="C_DEC", b="U_MCU", max_mm=3))
    assert dup(d) == []  # the doc's proximity entry is only proposed
    d["proximity_rules"][0] = approved(d["proximity_rules"][0])
    (f,) = dup(d)
    assert f.severity == "error" and "PROX-DECAP" in f.message and "limits" in f.message
    assert f.entry == "constraints/K1"
    assert has_errors(only(d))
    # another pair is not a duplicate
    assert dup({**d, "constraints": [con("CON-DIST", a="C_DEC", b="J_IN", max_mm=3)]}) == []


def ids(*refs: str) -> list[dict[str, str | None]]:
    n = {"U1": 1, "C1": 2, "R1": 3, "J1": 4, "C2": 5}
    return [{"id": SYM[n[r]], "ref": r, "pad": "1", "pinfunction": None, "pintype": "power_in"} for r in refs]


def test_dist_of_a_decoupling_capacitor_against_its_supply_pin() -> None:
    facts: dict[str, Any] = {
        "decap_candidates": [
            {
                "component": {"id": SYM[2], "ref": "C1"},
                "class": "decap",
                "nets": ["VCC", "GND"],
                "pins": ids("U1"),
            }
        ],
        "components": [],
        "connectors": [],
        "crystals": [],
    }
    d = with_cons(con("CON-DIST", a="C_DEC", b="U_MCU", max_mm=3))
    (f,) = dup(d, facts=facts)
    assert "PROX-DECAP" in f.message
    assert dup(with_cons(con("CON-DIST", a="C_DEC", b="U_MCU.1", max_mm=3)), facts=facts)  # that pad
    assert dup(with_cons(con("CON-DIST", a="C_DEC", b="U_MCU.3", max_mm=3)), facts=facts) == []  # another pad
    assert dup(with_cons(con("CON-DIST", a="C_DEC", b="J_IN", max_mm=3)), facts=facts) == []


def test_dist_of_a_crystal_and_of_protection_at_a_connector() -> None:
    facts: dict[str, Any] = {
        "decap_candidates": [],
        "crystals": [
            {
                "component": {"id": SYM[3], "ref": "R1"},
                "load_caps": [{"id": SYM[2], "ref": "C1"}],
                "clock_pins": ids("U1"),
            }
        ],
        "connectors": [{"component": {"id": SYM[4], "ref": "J1"}, "pin_count": 2, "edge_candidate": True}],
        "components": [
            {"id": SYM[1], "ref": "U1", "role": "ic", "lib_id": "L:USBLC6-2", "value": "USBLC6-2SC6"},
            {"id": SYM[4], "ref": "J1", "role": "connector", "lib_id": "L:X", "value": ""},
        ],
    }
    (f,) = dup(with_cons(con("CON-DIST", a="R_ONE", b="U_MCU", max_mm=3)), facts=facts)
    assert "PROX-CRIT" in f.message
    assert dup(with_cons(con("CON-DIST", a="R_ONE", b="C_DEC", max_mm=3)), facts=facts)
    (f,) = dup(with_cons(con("CON-DIST", a="U_MCU", b="J_IN", max_mm=3)), facts=facts)
    assert "ESD-FIRST" in f.message


def test_region_of_a_partition_and_of_a_board_rule_area() -> None:
    region = [[0, 0], [20, 0], [20, 20], [0, 20]]
    d = with_cons(con("CON-REGION", components=["U_MCU"], mode="keep_in", polygon_mm=region))
    d["partitions"] = [approved({**d["partitions"][0], "region_mm": region})]
    (f,) = dup(d)
    assert "PART-AD" in f.message
    d["partitions"][0]["region_mm"] = [[0, 0], [21, 0], [21, 20], [0, 20]]
    assert dup(d) == []
    # the fixture's rule area is (30..40, 10..20) mm board-local, its origin (10, 20) mm
    area = [[40, 30], [50, 30], [50, 40], [40, 40]]
    (f,) = dup(with_cons(con("CON-REGION", components=["*"], mode="keep_out", polygon_mm=area)))
    assert "HARD-KEEPOUT" in f.message
    assert dup(with_cons(con("CON-REGION", components=["*"], mode="keep_out", polygon_mm=SQUARE))) == []
    assert dup(with_cons(con("CON-REGION", components=["*"], mode="keep_in", polygon_mm=area))) == []


def test_orient_on_an_anchored_part_or_a_group_with_allowed_rotations() -> None:
    d = with_cons(con("CON-ORIENT", components=["J_IN"], allowed_rot_deg=[0]))
    assert dup(d) == []  # the anchor of J_IN has no rotation
    d["anchors"][0]["rot_deg"] = 90
    (f,) = dup(d)
    assert "HARD-ANCHOR" in f.message and "rot_tol_mdeg" in f.message
    d = with_cons(con("CON-ORIENT", components=["C_DEC"], allowed_rot_deg=[0]))
    d["groups"][0] = approved({**d["groups"][0], "allowed_rot_deg": [0, 180]})
    assert len(dup(d)) == 1


def test_net_length_of_a_matched_group_or_a_differential_pair() -> None:
    d = with_cons(con("CON-NET-LEN", net="USB_P", max_length_mm=50))
    d["matched_groups"] = [approved(entry("MG", nets=["USB_P+X", "USB_N"], max_length_mm=60))]
    (f,) = dup(d)
    assert "TIMING-PROXY" in f.message and "MG" in f.message
    d["matched_groups"][0].pop("max_length_mm")
    assert dup(d) == []
    d["diff_pairs"][0] = approved(d["diff_pairs"][0])
    (f,) = dup(d)
    assert "DIFF-COUPLE" in f.message
    # a pin-to-pin length on that net counts too
    d2 = with_cons(con("CON-NET-LEN", **{"from": "R_ONE.1", "to": "U_MCU.3"}, max_length_mm=50))
    d2["diff_pairs"] = d["diff_pairs"]
    assert len(dup(d2)) == 1


def test_a_duplicate_is_an_error_even_for_a_proposed_entry_and_blocks_approval() -> None:
    d = with_cons(con("CON-DIST", a="C_DEC", b="U_MCU", max_mm=3))
    d["proximity_rules"][0] = approved(d["proximity_rules"][0])
    fs = only(d)
    assert [f.severity for f in fs if f.code == "primitive-duplicates-rule"] == ["error"]
    assert d["constraints"][0]["status"] == "proposed"


# --------------------------------------------------------------------------- redundant


def redundant(d: dict[str, Any]) -> list[Finding]:
    return [f for f in only(d) if f.code == "primitive-redundant"]


def test_side_top_on_a_single_sided_board_is_redundant_information() -> None:
    d = with_cons(con("CON-SIDE", components=["R_ONE"], side="top"))
    (f,) = redundant(d)
    assert f.severity == "info" and not has_errors(only(d))
    assert redundant(with_cons(con("CON-SIDE", components=["R_ONE"], side="bottom"))) == []
    assert redundant(with_cons(con("CON-SIDE", components=["R_ONE"], same_side_as="U_MCU"))) == []
    two_sided = with_cons(
        con("CON-SIDE", components=["R_ONE"], side="top"),
        board={"single_sided_assembly": False, "provenance": {"by": "human"}, "status": "approved"},
    )
    assert redundant(two_sided) == []


def test_spread_over_the_parts_of_a_group_is_redundant_not_an_error() -> None:
    d = with_cons(con("CON-SPREAD", components=["C_DEC", "U_MCU"], max_extent_mm=8))  # G1 (proposed in doc)
    assert redundant(d) == []
    d["groups"][0] = approved(d["groups"][0])
    (f,) = redundant(d)
    assert f.severity == "info" and "G1" in f.message and "PROX-GROUP" in f.message
    assert not has_errors(only(d)) and dup(d) == []
    d["constraints"][0]["components"] = ["C_DEC", "U_MCU", "J_IN"]
    assert redundant(d) == []


# --------------------------------------------------------------------------- merge


def test_merge_identity_of_constraints() -> None:
    base = with_cons()
    base.pop("constraints")
    one = {
        "schema": "copperlint/intent@0",
        "constraints": [con("CON-DIST", "N1", a="C_DEC", b="U_MCU", max_mm=3)],
    }
    r1 = merge_proposal(base, one, static=STATIC)
    assert r1.added == ["constraints/N1"]
    again = merge_proposal(r1.doc, one, static=STATIC)
    assert again.duplicates == ["constraints/N1"] and not again.changed
    # the same pair by reference, reversed, with another id and another number: one entry
    other = {
        "schema": "copperlint/intent@0",
        "constraints": [con("CON-DIST", "N2", a="U1", b="C1", max_mm=2)],
    }
    r2 = merge_proposal(r1.doc, other, static=STATIC)
    assert r2.duplicates and "same as constraints/N1" in r2.duplicates[0]
    # another measure or another kind on the same pair is another entry
    third = {
        "schema": "copperlint/intent@0",
        "constraints": [con("CON-DIST", "N3", a="C_DEC", b="U_MCU", min_mm=1, measure="pad_gap")],
    }
    assert merge_proposal(r1.doc, third, static=STATIC).added == ["constraints/N3"]
    region = {
        "schema": "copperlint/intent@0",
        "constraints": [
            con("CON-REGION", "N4", components=["C_DEC"], mode="keep_out", polygon_mm=SQUARE),
            con(
                "CON-REGION", "N5", components=["C_DEC"], mode="keep_out", polygon_mm=[[1, 1], [6, 1], [6, 6]]
            ),
        ],
    }
    assert merge_proposal(r1.doc, region, static=STATIC).added == ["constraints/N4", "constraints/N5"]


def test_an_agent_cannot_bring_an_approved_constraint() -> None:
    prop = {
        "schema": "copperlint/intent@0",
        "constraints": [approved(con("CON-SIDE", "N1", components=["C_DEC"], side="top"))],
    }
    r = merge_proposal(with_cons(), prop, static=STATIC)
    assert not r.added and r.refused


def test_units_are_nm_free_here() -> None:
    assert MM == 1_000_000 and clone({"a": 1}) == {"a": 1}
