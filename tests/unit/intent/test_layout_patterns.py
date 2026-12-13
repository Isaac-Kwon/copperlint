"""``layout_patterns``: schema, semantic checks, approval policy kind and token rewriting."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator
from soft_board_builder import MM, Part, build

from copperlint.intent.approval import parse_policy
from copperlint.intent.entries import LIST_KINDS, entry_tokens, rewrite_tokens
from copperlint.intent.lint import CheckContext, check, policy_schema_errors

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[3] / "schemas" / "intent.schema.json").read_text("utf-8")
)
VALIDATOR = Draft202012Validator(SCHEMA)


def _two_pads(ref: str, a: str, b: str) -> Part:
    return Part(ref, pads=(("1", -MM, 0, a), ("2", MM, 0, b)))


def _board() -> Any:
    """Two channels (U, R, C), a connector per channel, a source IC U0 with two bank parts."""
    parts = [
        _two_pads("U1", "A1", "D12"),
        _two_pads("R1", "IN1", "A1"),
        _two_pads("C1", "A1", "GND"),
        _two_pads("U2", "A2", "D12"),
        _two_pads("R2", "IN2", "A2"),
        _two_pads("C2", "A2", "GND"),
        _two_pads("J1", "IN1", "GND"),
        _two_pads("J2", "IN2", "GND"),
        Part("U0", pads=(("1", 0, 0, "B1"), ("2", MM, 0, "B2"), ("3", 2 * MM, 0, "GND"))),
        _two_pads("RB1", "B1", "O1"),
        _two_pads("RB2", "B2", "O2"),
        Part("Q1", pads=(("1", 0, 0, "B1"), ("2", MM, 0, "B2"), ("3", 2 * MM, 0, "GND"))),
    ]
    return build(parts)[0]


STATIC = _board()


def entry(id_: str, kind: str, status: str = "approved", **fields: Any) -> dict[str, Any]:
    return {"id": id_, "kind": kind, "status": status, "provenance": {"by": "human"}, **fields}


def array(**over: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "roles": ["adc", "r", "c"],
        "channels": [{"id": "CH1", "parts": ["U1", "R1", "C1"]}, {"id": "CH2", "parts": ["U2", "R2", "C2"]}],
        "lattice": {"pitch_mm": [0, 7.5]},
    }
    fields.update(over)
    return entry("adc", "array", **fields)


def chain(**over: Any) -> dict[str, Any]:
    return entry("adc_chain", "chain", **{"links": [{"from": "U1.2", "to": "U2.2"}], "array": "adc", **over})


def rail(**over: Any) -> dict[str, Any]:
    fields = {"parts": ["J1", "J2"], "edge": "W", "pitch_mm": 7.5, "array": "adc", **over}
    return entry("jacks", "edge_rail", **fields)


def bank(**over: Any) -> dict[str, Any]:
    fields = {"source": "U0", "source_pins": ["U0.1", "U0.2"], "parts": ["RB1", "RB2"], **over}
    return entry("ctl_bank", "bank", **fields)


GOOD: list[dict[str, Any]] = [
    array(order_from={"chain": "adc_chain"}),
    entry(
        "outs",
        "mirror",
        relation="mirror_x",
        axis_mm=50,
        channels=[{"id": "L", "parts": ["U1", "R1"]}, {"id": "R", "parts": ["U2", "R2"]}],
    ),
    chain(),
    entry("run", "chain", links=[{"from": "U1.2", "to": "U2.2"}], lattice={"pitch_mm": [5, 0]}),
    entry("fl", "flow", stages=[["J1"], ["R1"], ["U1"]], direction="E", gap_mm=1.0),
    entry("fl2", "flow", "proposed", analog_channel="CH1", direction="E"),
    bank(axis="x", pitch_mm=1.27),
    rail(ascending=True, inset_mm=2),
    entry("row1", "row", parts=["R1", "R2"], axis="x", pitch_mm=2, rotation_deg=90),
    entry("tidy1", "tidy", parts=["C1", "C2"], grid_mm=0.5, rotation="same"),
    entry("rooms1", "rooms", blocks=[{"id": "a", "parts": ["U1"]}, {"id": "b", "groups": ["G1"]}], gap_mm=1),
    entry("tp", "testpoints", parts=["J1"], pitch_mm=2.54, side="bottom"),
]


def doc(*entries: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "copperlint/intent@0",
        "project": {"name": "synthetic"},
        "layout_patterns": list(entries),
    }


def findings(*entries: dict[str, Any]) -> list[tuple[str, str, str]]:
    """``(code, severity, entry)`` of the pattern findings and of the schema findings."""
    found = check(doc(*entries), CheckContext(static=STATIC))
    codes = ("pattern_", "mirror_", "chain_", "rail_", "bank_", "flow_", "schema")
    return [(f.code, f.severity, f.entry or "") for f in found if f.code.startswith(codes)]


def codes(*entries: dict[str, Any]) -> set[str]:
    return {code for code, _, _ in findings(*entries)}


def test_every_kind_passes_schema_and_linter() -> None:
    assert not list(VALIDATOR.iter_errors(doc(*GOOD)))
    # one part serves several entries here; only the flow over a channel that is not there is reported
    found = [f for f in findings(*GOOD) if f[0] != "pattern_member_twice"]
    assert found == [("flow_ref", "warning", "layout_patterns/fl2")]


def test_channel_table_with_tokens_and_nulls_validates() -> None:
    text = """
    - id: adc
      kind: array
      status: proposed
      provenance: {by: auto, source: patterns-detect@1, evidence: "8 instances of sheet adc_ch"}
      roles: [adc, r_in, c_filt, c_dec]
      lead: 0
      reference: 0
      channels:
        - {id: CH1, parts: [/s1/u, /s1/r, /s1/c1, /s1/c2]}
        - {id: CH2, parts: [/s2/u, /s2/r, null, /s2/c2]}
      lattice:
        pitch_mm: [0, 7.5]
        per_row: 8
        row_pitch_mm: [12, 0]
        order: row_major
      order_from: {chain: adc_chain}
    - id: adc_chain
      kind: chain
      status: proposed
      provenance: {by: auto}
      links: [{from: U1.DOUT, to: U2.DIN}]
    """
    assert not list(VALIDATOR.iter_errors(doc(*yaml.safe_load(text))))


@pytest.mark.parametrize(
    "bad",
    [
        {**array(), "extra": 1},
        {**array(), "kind": "labels"},
        {**array(), "relation": "mirror_x"},
        {**bank(), "edge": "N"},
        entry("m", "mirror", channels=[{"id": "L", "parts": ["U1"]}]),
        entry("f", "flow", direction="E"),
        entry("f", "flow", direction="E", stages=[["J1"], ["R1"]], analog_channel="x"),
        rail(edge="up"),
        array(channels=[{"id": "bad id", "parts": ["U1"]}]),
        array(channels=[{"id": "C", "parts": ["U1"]}] * 65),
    ],
)
def test_schema_rejects(bad: dict[str, Any]) -> None:
    assert list(VALIDATOR.iter_errors(doc(bad)))


def _channels(*parts: list[str | None]) -> list[dict[str, Any]]:
    return [{"id": f"CH{i + 1}", "parts": p} for i, p in enumerate(parts)]


@pytest.mark.parametrize(
    ("code", "entries"),
    [
        ("pattern_width", [array(channels=_channels(["U1", "R1", "C1"], ["U2", "R2"]))]),
        ("pattern_width", [array(roles=["adc"])]),
        ("pattern_lead", [array(lead=3)]),
        ("pattern_lead", [array(channels=_channels(["U1", "R1", "C1"], [None, "R2", "C2"]))]),
        ("pattern_reference", [array(reference=2)]),
        ("pattern_member_twice", [array(channels=_channels(["U1", "R1", "C1"], ["U2", "R1", "C2"]))]),
        ("pattern_member_twice", [bank(parts=["RB1", "RB1"])]),
        ("mirror_channels", [entry("m", "mirror", relation="mirror_y", channels=_channels(["U1"]))]),
        ("pattern_lattice", [array(lattice={"pitch_mm": [0, 0]})]),
        ("pattern_lattice", [array(lattice={"pitch_mm": [0, 7.5], "per_row": 0})]),
        ("pattern_lattice", [array(lattice={"pitch_mm": [0, 7.5], "per_row": 1})]),
        (
            "pattern_lattice",
            [array(lattice={"pitch_mm": [0, 7.5], "per_row": 1, "row_pitch_mm": [0, 15]})],
        ),
        ("chain_path", [chain(links=[{"from": "U1.2", "to": "U2.2"}, {"from": "R1.1", "to": "R2.1"}])]),
        ("chain_path", [chain(links=[{"from": "U1.2", "to": "U2.2"}, {"from": "U2.1", "to": "U1.1"}])]),
        ("chain_path", [array(), chain(links=[{"from": "U2.2", "to": "U1.2"}])]),
        ("chain_path", [chain(array="nothing")]),
        ("pattern_order_from", [array(order_from={"chain": "nothing"})]),
        (
            "pattern_order_from",
            [array(order_from={"chain": "c"}), entry("c", "chain", links=[{"from": "U2.2", "to": "U1.2"}])],
        ),
        ("pattern_order_from", [array(order_from={"rail": "jacks"}), rail(parts=["J2", "J1"])]),
        ("rail_tie", [array(), rail(pitch_mm=7.51)]),
        ("rail_tie", [array(), rail(edge="N")]),
        ("rail_tie", [rail(array="nothing")]),
        ("bank_shape", [bank(source_pins=["U0.1"])]),
        ("bank_shape", [bank(source_pins=["U0.1", "U1.2"])]),
        ("bank_shape", [bank(source_pins=["U0.1", "U0.9"])]),
        ("bank_shape", [bank(parts=["RB1", "Q1"])]),
        ("flow_ref", [entry("f", "flow", analog_channel="CH1", direction="E")]),
    ],
)
def test_semantic_code(code: str, entries: list[dict[str, Any]]) -> None:
    assert code in codes(*entries)
    assert "schema" not in codes(*entries)


def test_order_and_rail_that_agree() -> None:
    assert findings(array(order_from={"rail": "jacks"}), rail()) == []
    assert findings(array(order_from={"chain": "adc_chain"}), chain()) == []


def test_part_in_two_approved_tables_is_a_warning() -> None:
    other = {**array(), "id": "again"}
    found = findings(array(), other)
    assert found and {(c, s, e) for c, s, e in found} == {
        ("pattern_member_twice", "warning", "layout_patterns/again")
    }
    assert findings(array(), {**other, "status": "proposed"}) == []


def test_flow_over_an_approved_analog_channel() -> None:
    d = doc(entry("f", "flow", analog_channel="CH1", direction="E"))
    d["analog_channels"] = [
        {
            "id": "CH1",
            "status": "approved",
            "provenance": {"by": "human"},
            "stages": [{"role": "connector", "parts": ["J1"]}, {"role": "series_r", "parts": ["R1"]}],
        }
    ]
    assert not [f for f in check(d, CheckContext(static=STATIC)) if f.code == "flow_ref"]


def test_without_a_board_the_shape_checks_still_run() -> None:
    found = check(doc(array(reference=5)), CheckContext())
    assert "pattern_reference" in {f.code for f in found}


def test_approval_policy_takes_the_kind() -> None:
    assert "layout_patterns" in LIST_KINDS
    raw = {
        "schema": "copperlint/approval-policy@0",
        "agent_may_propose": ["layout_patterns"],
        "auto_approve": [{"name": "patterns", "kinds": ["layout_patterns"], "by": ["auto"]}],
    }
    assert policy_schema_errors(raw) == []
    parse_policy("p.yaml", raw)


def test_tokens_are_rewritten_after_a_reannotation() -> None:
    renamed = {"U1": "U11", "U2": "U12", "R1": "R11", "J1": "J11", "U0": "U10", "RB1": "RB11"}

    def new(token: str) -> str:
        return renamed.get(token, token)

    out = rewrite_tokens("layout_patterns", array(channels=_channels(["U1", None], ["U2", "R1"])), new)
    assert [c["parts"] for c in out["channels"]] == [["U11", None], ["U12", "R11"]]
    assert rewrite_tokens("layout_patterns", chain(), new)["links"] == [{"from": "U11.2", "to": "U12.2"}]
    flow = entry("f", "flow", stages=[["J1"], ["R1"]], direction="E")
    assert rewrite_tokens("layout_patterns", flow, new)["stages"] == [["J11"], ["R11"]]
    got = rewrite_tokens("layout_patterns", bank(), new)
    assert (got["source"], got["source_pins"], got["parts"]) == ("U10", ["U10.1", "U10.2"], ["RB11", "RB2"])
    rooms = entry("r", "rooms", blocks=[{"id": "a", "parts": ["U1"]}])
    assert rewrite_tokens("layout_patterns", rooms, new)["blocks"] == [{"id": "a", "parts": ["U11"]}]
    original = array()
    before = copy.deepcopy(original)
    assert len(entry_tokens("layout_patterns", original)) == 6
    assert original == before
