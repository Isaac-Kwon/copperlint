"""Connections closed although a HARD rule breaks: the HARD findings of the routed copy that are new or larger
than on the input, reported per routed net."""

from __future__ import annotations

from typing import Any

from copperlint.routing import _hard_rises, summary_text  # pyright: ignore[reportPrivateUsage]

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
    assert "FORCE-CLOSED: 2 connection(s)" in text
    assert "CLK: TIMING-LEN over by 1.234 mm (TIMING-LEN:0a1b2c3d4e5f)" in text
    body["force_closed"] = []
    assert "FORCE-CLOSED" not in summary_text({"body": body})
