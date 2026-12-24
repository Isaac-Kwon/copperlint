"""Connections closed although a HARD rule breaks: the HARD findings of the routed copy that are new or larger
than on the input, reported per routed net."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from wire_support import strip_copper

from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.routing import (
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _hard_rises,  # pyright: ignore[reportPrivateUsage]
    route_file,
    summary_text,
)
from copperlint.rules.engine import lint
from copperlint.solver.route import RouteOptions

ROOT = Path(__file__).resolve().parents[3]
BOARD = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"
SCHEMA = ROOT / "schemas" / "route.schema.json"
OPTIONS = RouteOptions(iterations=2, budget=300_000)
# nets of the fixture that the bounded run routes completely
PICK = ["/THERMISTOR", "Net-(C1-Pad1)"]

NETS = [
    {"net": "CLK", "routed_connections": 2},
    {"net": "DATA", "routed_connections": 1},
    {"net": "IDLE", "routed_connections": 0},
]


def _row(fid: str, mm: float, nets: list[str], refs: list[str] | None = None) -> dict[str, Any]:
    return {"id": fid, "rule": fid.split(":")[0], "magnitude_mm": mm, "nets": nets, "refs": refs or ["U1"]}


def test_new_timing_len_rise_is_listed() -> None:
    after = [_row("TIMING-LEN:0a1b2c3d4e5f", 1.5, ["CLK"], ["U2", "U1"])]
    got = _hard_rises([], after, NETS)
    assert got == [
        {
            "net": "CLK",
            "rule": "TIMING-LEN",
            "finding": "TIMING-LEN:0a1b2c3d4e5f",
            "magnitude_nm": 1_500_000,
            "rise_nm": 1_500_000,
            "connections": 2,
            "refs": ["U1", "U2"],
        }
    ]


def test_no_rise_gives_an_empty_list() -> None:
    row = _row("HARD-OVERLAP:aaaaaaaaaaaa", 0.2, [])
    assert _hard_rises([row], [row], NETS) == []
    assert _hard_rises([row], [_row("HARD-OVERLAP:aaaaaaaaaaaa", 0.1, [])], NETS) == []
    assert _hard_rises([], [], NETS) == []


def test_a_grown_finding_reports_the_difference() -> None:
    before = [_row("TIMING-LEN:0a1b2c3d4e5f", 0.5, ["CLK"])]
    after = [_row("TIMING-LEN:0a1b2c3d4e5f", 1.25, ["CLK"])]
    (e,) = _hard_rises(before, after, NETS)
    assert (e["magnitude_nm"], e["rise_nm"]) == (1_250_000, 750_000)


def test_a_finding_without_a_routed_net_is_kept_with_null() -> None:
    (e,) = _hard_rises([], [_row("TIMING-LEN:111111111111", 0.3, ["IDLE"])], NETS)
    assert e["net"] is None and e["connections"] == 0


def test_entries_are_sorted_by_net_rule_finding() -> None:
    after = [
        _row("TIMING-LEN:bbbbbbbbbbbb", 0.4, ["DATA", "CLK"]),
        _row("TIMING-LEN:aaaaaaaaaaaa", 0.4, ["CLK"]),
        _row("HARD-OVERLAP:cccccccccccc", 0.1, []),
    ]
    got = _hard_rises([], after, NETS)
    assert [(e["net"], e["finding"]) for e in got] == [
        (None, "HARD-OVERLAP:cccccccccccc"),
        ("CLK", "TIMING-LEN:aaaaaaaaaaaa"),
        ("CLK", "TIMING-LEN:bbbbbbbbbbbb"),
        ("DATA", "TIMING-LEN:bbbbbbbbbbbb"),
    ]


def test_summary_prints_the_block_only_with_entries() -> None:
    entry = _hard_rises([], [_row("TIMING-LEN:0a1b2c3d4e5f", 1.234, ["CLK"])], NETS)
    body: dict[str, Any] = {
        "counts": {
            "routed": 1,
            "connections": 1,
            "nets": 1,
            "tracks": 1,
            "vias": 0,
            "zones": 0,
            "joins": {"thermal": 0, "solid": 0, "trace": 0},
        },  # fmt: skip
        "nets": [],
        "tombstone": {"guarded": []},
        "notes": [],
        "force_closed": entry,
    }
    text = summary_text({"body": body})
    assert "FORCE-CLOSED: 1 entry on 2 connection(s)" in text
    assert "CLK: TIMING-LEN over by 1.234 mm (TIMING-LEN:0a1b2c3d4e5f)" in text
    body["force_closed"] = []
    assert "FORCE-CLOSED" not in summary_text({"body": body})


def test_a_new_finding_with_magnitude_zero_is_a_rise() -> None:
    row = _row("VIA-IN-PAD:requires:aaaaaaaaaaaa", 0.0, ["CLK"])
    (e,) = _hard_rises([], [row], NETS)
    assert (e["magnitude_nm"], e["rise_nm"]) == (0, 0)
    assert _hard_rises([row], [row], NETS) == []


def test_a_zero_magnitude_entry_prints_breaks() -> None:
    entry = _hard_rises([], [_row("VIA-IN-PAD:requires:aaaaaaaaaaaa", 0.0, ["CLK"])], NETS)
    text = summary_text({"body": _body(entry)})
    assert "CLK: breaks VIA-IN-PAD (VIA-IN-PAD:requires:aaaaaaaaaaaa)" in text
    assert "over by" not in text


def test_a_chain_label_names_each_routed_part() -> None:
    (a, b) = _hard_rises([], [_row("TIMING-LEN:cccccccccccc", 0.7, ["CLK+DATA"])], NETS)
    assert (a["net"], a["connections"]) == ("CLK", 2)
    assert (b["net"], b["connections"]) == ("DATA", 1)
    (e,) = _hard_rises([], [_row("TIMING-LEN:dddddddddddd", 0.7, ["IDLE+OTHER"])], NETS)
    assert e["net"] is None


def test_a_label_is_split_only_when_it_is_no_board_net() -> None:
    nets = [*NETS, {"net": "IN", "routed_connections": 3}, {"net": "IN+", "routed_connections": 0}]
    (e,) = _hard_rises([], [_row("TIMING-LEN:eeeeeeeeeeee", 0.7, ["IN+"])], nets)
    assert e["net"] is None  # IN+ is a board net, not a chain through IN
    (e,) = _hard_rises([], [_row("TIMING-LEN:eeeeeeeeeeee", 0.7, ["IN+"])], nets[:4], ["IN", "IN+"])
    assert e["net"] is None  # the same when the board's own list names IN+


def _body(entry: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "counts": {
            "routed": 1,
            "connections": 1,
            "nets": 1,
            "tracks": 1,
            "vias": 0,
            "zones": 0,
            "joins": {"thermal": 0, "solid": 0, "trace": 0},
        },  # fmt: skip
        "nets": [],
        "tombstone": {"guarded": []},
        "notes": [],
        "force_closed": entry,
    }


def test_the_block_comes_right_after_the_first_line_and_counts_a_net_once() -> None:
    common = {"net": "CLK", "magnitude_nm": 1, "rise_nm": 1, "connections": 2, "refs": []}
    entry = [
        {**common, "rule": "TIMING-LEN", "finding": "TIMING-LEN:a"},
        {**common, "rule": "TIMING-SKEW", "finding": "TIMING-SKEW:b"},
    ]
    body = _body(entry)
    body["nets"] = [
        {
            "net": "X",
            "status": "partial",
            "routed_connections": 0,
            "connections": 1,
            "method": "m",
            "unrouted": [],
        }
    ]
    lines = summary_text({"body": body}).splitlines()
    assert lines[1].startswith("FORCE-CLOSED: 2 entries on 2 connection(s)")
    assert lines[4].startswith("pad joins")


def _run(tmp_path: Path, name: str, intent: dict[str, Any] | None, **kw: Any) -> Any:
    src = tmp_path / "in" / "board.kicad_pcb"
    if not src.exists():
        src.parent.mkdir()
        src.write_bytes(strip_copper(BOARD.read_bytes().decode("utf-8")).encode("utf-8"))
    (tmp_path / name).mkdir()
    return route_file(
        src, tmp_path / name / "out.kicad_pcb", options=OPTIONS, refill=False, intent=intent, **kw
    )


def _group_intent() -> dict[str, Any]:
    group = {
        "id": "G1",
        "nets": PICK,
        "status": "approved",
        "provenance": {"by": "human", "source": "test"},
        "max_length_mm": 0.1,
    }
    return {
        "schema": "copperlint/intent@0",
        "project": {"name": "t"},
        "attestations": [],
        "matched_groups": [group],
    }


def _fresh_hard_ids(out: Any) -> set[str]:
    after = parse_board(out.text)
    idoc = load_intent(_group_intent())
    facts = _board_provider(out.text, after, None)(after.static, after.placement, after.routing, idoc)
    body = lint(
        after.static, after.placement, after.routing, idoc, load_fab(None), default_ruleset(), facts=facts
    )["body"]
    return {v["id"] for v in body["violations"] if v["tier"] == "HARD"}


def test_a_length_limit_on_routed_nets_is_force_closed(tmp_path: Path) -> None:
    plain = _run(tmp_path, "a", None)
    assert plain.result["body"]["force_closed"] == []
    assert plain.result["body"]["counts"]["force_closed"] == 0
    assert "FORCE-CLOSED" not in summary_text(plain.result)

    out = _run(tmp_path, "b", _group_intent())
    body = out.result["body"]
    got = body["force_closed"]
    assert body["counts"]["force_closed"] == len(got) >= 2
    assert {e["rule"] for e in got} == {"TIMING-LEN"}
    assert {e["net"] for e in got} >= set(PICK)
    assert all(e["magnitude_nm"] > 0 and e["connections"] >= 1 for e in got)
    assert {e["finding"] for e in got} <= _fresh_hard_ids(out)
    assert "FORCE-CLOSED" in summary_text(out.result)
    # earlier HARD findings of the input that the run did not change are not listed
    assert not any(e["rule"] != "TIMING-LEN" for e in got)
    assert any(i.startswith("TIMING-PROXY-MAX") for i in _fresh_hard_ids(out))
    schema = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    for doc in (plain.result, out.result):
        assert not list(schema.iter_errors(doc))


def test_two_runs_agree(tmp_path: Path) -> None:
    one = _run(tmp_path, "a", _group_intent())
    two = _run(tmp_path, "b", _group_intent())
    assert one.result["body"]["force_closed"] == two.result["body"]["force_closed"]
    assert one.result["envelope"]["body_hash"] == two.result["envelope"]["body_hash"]


def test_the_hard_pass_equals_the_hard_rows_of_a_full_lint(tmp_path: Path) -> None:
    from copperlint.routing import _hard_rows  # pyright: ignore[reportPrivateUsage]

    out = _run(tmp_path, "a", _group_intent(), lint_after=True)
    after = parse_board(out.text)
    idoc = load_intent(_group_intent())
    facts = _board_provider(out.text, after, None)(after.static, after.placement, after.routing, idoc)
    rows = _hard_rows(after.static, after.placement, after.routing, idoc, load_fab(None), facts)
    assert {r["id"] for r in rows} == _fresh_hard_ids(out)


@pytest.mark.parametrize("magnitude", [0, 5_000_000])
def test_route_schema_accepts_the_entry(magnitude: int) -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    item = schema["properties"]["body"]["properties"]["force_closed"]["items"]
    entry = {
        "net": None, "rule": "R", "finding": "R:a", "magnitude_nm": magnitude, "rise_nm": magnitude,
        "connections": 0, "refs": [],
    }  # fmt: skip
    assert not list(Draft202012Validator({**item, "$defs": schema["$defs"]}).iter_errors(entry))
