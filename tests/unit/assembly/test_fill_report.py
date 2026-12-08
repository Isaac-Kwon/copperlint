"""The fill report of a planner spec: lost ties with why, loose parts per block, paged views."""

from __future__ import annotations

from typing import Any, cast

import pytest

from copperlint.daemon.errors import ServiceError
from copperlint.intent.assembly import report as asm_report
from copperlint.intent.assembly.author import author
from copperlint.intent.assembly.params import DEFAULT
from copperlint.mcp import tools
from copperlint.mcp.paging import BUDGET, LruMap, size

from .boards import build, cap
from .test_pin_ties import ldo, ldo_parts, load

ACTOR = "agent:claude-code-1a2b3c4d"


def test_a_tie_cut_by_a_block_boundary_is_reported_with_its_master() -> None:
    parts = [ldo(), *ldo_parts(), load("U2", "VOUT", "B"), cap("C9", "VOUT", sheet="B")]
    static, facts, intent = build(parts)
    spec = {
        "groups": [
            {
                "id": "blk-pwr",
                "members": ["C1", "C2", "R1", "R2", "R3", "R4", "C9"],  # C9 is U2's decap, not the LDO's
                "children": [{"id": "ldo", "seed": "U1", "members": ["U1", "C3"]}],
            },
            {"id": "blk-load", "children": [{"id": "load", "members": ["U2"]}]},
        ]
    }
    out = author(spec, static, facts, intent, DEFAULT, board_file="b", actor=ACTOR)
    rep = out.report
    lost = [d for d in rep["lost"] if d["ref"] == "C9"]
    assert lost == [
        {
            "ref": "C9", "block": "blk-pwr", "master": "U2", "rule": "PROX-DECAP", "via": lost[0]["via"],
            "why": "boundary", "in": "blk-pwr", "master_in": "load",
        }
    ]  # fmt: skip
    loose = {blk["block"]: blk["parts"] for blk in rep["loose"]}
    assert {"ref": "C9", "why": "boundary", "detail": "U2 in load"} in loose["blk-pwr"]
    assert rep["summary"]["lost"].get("boundary") == 1
    added = {a["ref"]: a for lf in rep["leaves"] for a in lf["add"]}
    assert added["C2"]["on"] == "VOUT" and added["C1"]["on"] == "+15V"  # the rail of each tie
    again = author(spec, static, facts, intent, DEFAULT, board_file="b", actor=ACTOR)
    assert again.report == rep  # deterministic


REPORT: dict[str, Any] = {
    "summary": {"fill": True, "parts": 3},
    "warnings": [{"code": "fill_note", "detail": "x" * 300}],
    "lost": [
        {
            "ref": "C9",
            "block": "b1",
            "master": "U2",
            "rule": "PROX-DECAP",
            "via": "sheet",
            "why": "boundary",
            "in": "b1",
            "master_in": "l2",
        },
    ],  # fmt: skip
    "loose": [
        {
            "block": "b1",
            "parts": [{"ref": "C9", "why": "boundary", "detail": "U2 in l2"}, {"ref": "D1", "why": "no_tie"}],
        },
        {"block": "b2", "parts": [{"ref": f"R{i}", "why": "no_tie"} for i in range(200)]},
    ],
    "leaves": [
        {
            "leaf": "l1",
            "block": "b1",
            "seed": "U1",
            "new": True,
            "add": [{"ref": "C1", "rule": "PWR-CIN-ORDER", "via": "regulator_pin:IN", "on": "+15V"}],
        },
    ],  # fmt: skip
    "mirrors": [{"mirror": "m2", "of": "m1", "by": "refs +2", "pairs": [["U1", "U3"]], "skipped": ["U9"]}],
}


def test_report_rows_compact_full_and_filtered() -> None:
    rows = asm_report.rows(REPORT, "compact")
    assert [sec for sec, _ in rows] == [
        "warnings",
        "lost",
        "loose",
        "loose",
        "loose",
        "loose",
        "leaves",
        "mirrors",
    ]
    assert rows[1][1] == {"ref": "C9", "master": "U2", "why": "boundary", "tie": "PROX-DECAP sheet",
                          "in": "b1", "master_in": "l2"}  # fmt: skip
    assert rows[2][1] == {"block": "b1", "boundary": ["C9 (U2 in l2)"], "no_tie": ["D1"]}
    assert 0 < len(rows[3][1]["no_tie"]) <= asm_report.CHUNK and rows[4][1]["cont"] is True  # long rows split
    assert rows[6][1] == {"leaf": "l1", "seed": "U1", "add": ["C1 regulator_pin:IN +15V"], "new": True}
    assert rows[7][1] == {"mirror": "m2", "of": "m1", "by": "refs +2", "pairs": "U1=U3", "skipped": ["U9"]}
    assert rows[0][1]["detail"] == "x" * 300  # warnings uncut
    full = asm_report.rows(REPORT, "full")
    assert full[1][1] == REPORT["lost"][0] and full[6][1]["add"] == REPORT["leaves"][0]["add"]
    only = asm_report.rows(REPORT, "compact", ["b2"])
    assert {sec for sec, _ in only} == {"warnings", "loose"}  # warnings are never filtered out
    assert asm_report.rows(REPORT, "summary") == []
    page = asm_report.page("compact", {"n": 1}, rows[:3])
    assert page == {"view": "compact", "summary": {"n": 1}, "warnings": [rows[0][1]], "lost": [rows[1][1]],
                    "loose": [rows[2][1]]}  # fmt: skip


class _Env:
    def __init__(self) -> None:
        self.filters: LruMap[dict[str, Any]] = LruMap(64)


class _Sess:
    sid = "s1"


def _big() -> dict[str, Any]:
    leaves = [
        {"leaf": f"blk{i // 20}.U{i}", "block": f"blk{i // 20}", "seed": f"U{i}", "new": True,
         "add": [{"ref": f"C{10 * i + k}", "rule": "PROX-DECAP", "via": "sheet", "on": f"VDD{i}"}
                 for k in range(4)]}
        for i in range(400)
    ]  # fmt: skip
    return {"summary": {"fill": True, "parts": 2000}, "warnings": [{"code": "w", "detail": "d"}], "lost": [],
            "loose": [], "leaves": leaves, "mirrors": []}  # fmt: skip


def test_the_report_pages_in_the_budget_and_the_cursor_reads_the_rest() -> None:
    env, sess = _Env(), _Sess()
    report = _big()
    head = {"session": "s1", "plan_hash_after": "sha256:" + "a" * 64, "doc_hash_after": "sha256:" + "b" * 64,
            "written": False, "dry_run": True, "diff": {"added": [f"g{i}" for i in range(100)]}}  # fmt: skip
    out = dict(head)
    tools._attach_report(cast(Any, env), "s1", out, report, {})  # pyright: ignore[reportPrivateUsage]
    pages = [out]
    while pages[-1]["page"]["next_cursor"]:
        nxt = tools._propose_page(  # pyright: ignore[reportPrivateUsage]
            cast(Any, env), cast(Any, sess), {"session": "s1", "cursor": pages[-1]["page"]["next_cursor"]}
        )
        pages.append(nxt)
    assert len(pages) > 3 and all(size(p) <= BUDGET for p in pages)
    assert "summary" in pages[0]["report"] and all("summary" not in p["report"] for p in pages[1:])
    assert all(  # a cursor page writes nothing and says whose report it carries
        p["of_call"] == {k: head[k] for k in tools._REPORT_HEAD}
        and p["written"] is False
        and "plan_hash_after" not in p  # pyright: ignore[reportPrivateUsage]
        for p in pages[1:]
    )
    got = [(sec, row) for p in pages for sec in asm_report.SECTIONS for row in p["report"].get(sec, [])]
    assert got == asm_report.rows(report, "compact")  # every row once, in order
    assert sum(p["page"]["returned"] for p in pages) == pages[0]["page"]["total"]
    again = dict(head)
    tools._attach_report(cast(Any, env), "s1", again, report, {})  # pyright: ignore[reportPrivateUsage]
    assert again == out  # deterministic, cursor included
    with pytest.raises(ServiceError) as info:
        tools._propose_page(  # pyright: ignore[reportPrivateUsage]
            cast(Any, env), cast(Any, sess), {"cursor": out["page"]["next_cursor"], "start": "planner"}
        )
    assert info.value.code == "invalid_arguments"
    summary = dict(head)
    tools._attach_report(cast(Any, env), "s1", summary, report, {"report": "summary"})  # pyright: ignore[reportPrivateUsage]
    assert summary["report"] == {"view": "summary", "summary": report["summary"]}
    assert summary["page"]["total"] == 0 and summary["page"]["next_cursor"] is None


def _follow(env: _Env, out: dict[str, Any]) -> list[dict[str, Any]]:
    pages, seen = [out], set[str]()
    while cur := pages[-1]["page"]["next_cursor"]:
        assert cur not in seen  # a cursor never comes back: every page moves on
        seen.add(cur)
        pages.append(
            tools._propose_page(cast(Any, env), cast(Any, _Sess()), {"session": "s1", "cursor": cur})  # pyright: ignore[reportPrivateUsage]
        )
    return pages


def test_long_rows_and_warnings_are_split_and_a_cursor_always_moves_on() -> None:
    adds = [
        {"ref": f"C{1000 + k}", "rule": "PROX-DECAP", "via": "pin_net", "on": "+0V85_VCCINT_FPGA"}
        for k in range(80)
    ]
    long = "300 staged/placed cluster(s) changed: " + ", ".join(f"blk-analog-ch{i}.U{i}" for i in range(300))
    leaf = {"leaf": "fpga.U1", "block": "fpga", "seed": "U1", "new": True, "add": adds}
    report = {"summary": {"fill": True}, "lost": [], "loose": [], "mirrors": [],
              "warnings": [{"code": "restarted", "detail": long}], "leaves": [leaf]}  # fmt: skip
    for view in ("full", "compact"):
        env = _Env()
        out: dict[str, Any] = {"session": "s1", "plan_hash_after": None, "written": False}
        tools._attach_report(cast(Any, env), "s1", out, report, {"report": view})  # pyright: ignore[reportPrivateUsage]
        pages = _follow(env, out)
        assert all(size(p) <= BUDGET for p in pages)
        got = [row for p in pages for sec in asm_report.SECTIONS for row in p["report"].get(sec, [])]
        assert "".join(r["detail"] for r in got if "detail" in r) == long  # the warning in full, in pieces
        assert [a["ref"] if view == "full" else a.split()[0] for r in got for a in r.get("add", [])] == [
            a["ref"] for a in adds
        ]


def test_a_row_over_the_budget_alone_is_cut_and_the_cursor_moves_on(monkeypatch: pytest.MonkeyPatch) -> None:
    big = [("warnings", {"code": "x", "detail": "y" * 9000}), ("warnings", {"code": "z", "detail": "w"})]
    monkeypatch.setattr(asm_report, "rows", lambda *_a, **_k: list(big))  # pyright: ignore[reportUnknownLambdaType]
    env = _Env()
    out: dict[str, Any] = {"session": "s1", "plan_hash_after": None, "written": False}
    tools._attach_report(cast(Any, env), "s1", out, {"summary": {}}, {})  # pyright: ignore[reportPrivateUsage]
    assert out["page"]["returned"] == 0 and out["page"]["offset"] == 0  # the first page: no room, a cursor
    pages = _follow(env, out)
    assert all(size(p) <= BUDGET for p in pages)
    got = [row for p in pages for row in p["report"].get("warnings", [])]
    assert got[0]["cut"] is True and got[0]["code"] == "x" and len(got[0]["detail"]) < 9000
    assert got[1] == {"code": "z", "detail": "w"}
    with pytest.raises(ServiceError) as info:  # another tool's query under a forged cursor: expired
        env.filters.put("deadbeef", {"rule": ["X"]})
        cur = tools.encode_cursor("propose_assembly", "sha256:0", "deadbeef", 0, "s1")
        tools._propose_page(cast(Any, env), cast(Any, _Sess()), {"cursor": cur})  # pyright: ignore[reportPrivateUsage]
    assert info.value.code == "cursor_expired"
