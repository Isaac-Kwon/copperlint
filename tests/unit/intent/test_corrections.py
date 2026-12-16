"""Correction rows: a person's move and the findings near it that went against them (pure)."""

from __future__ import annotations

from typing import Any

from copperlint.intent.corrections import by_rule, findings_near, report_json, rows, scan


def _v(vid: str, *, rule: str = "R-1", tier: str = "SOFT", ids: Any = (), at: Any = None, **kw: Any) -> dict:
    out = {"id": vid, "rule": rule, "tier": tier, "ids": list(ids), "refs": [], "measured": 1.0, "at_mm": at}
    out.update(kw)
    return out


def _body(*vs: dict) -> dict:
    return {"violations": list(vs)}


MOVED = {"c1": ((10_000_000, 10_000_000), (20_000_000, 10_000_000))}


def test_findings_near_by_name_and_by_one_millimetre() -> None:
    before = _body(_v("a", ids=["c1"], cost=1.0), _v("far", at=[50.0, 50.0], cost=1.0))
    after = _body(
        _v("a", ids=["c1"], cost=2.0),
        _v("edge", at=[11.0, 10.0], cost=1.0),  # 1 000 000 nm from the old origin: in
        _v("out", at=[11.000001, 10.0], cost=1.0),  # 1 000 001 nm: out
        _v("new_pos", at=[20.0, 10.5], cost=1.0),  # near where it went
        _v("far", at=[50.0, 50.0], cost=1.0),
    )
    got, truncated = findings_near(before, after, MOVED)
    assert [f["id"] for f in got] == ["a", "edge", "new_pos"] and truncated == 0
    assert got[0]["before"] == {"measured": 1.0, "cost": 1.0} and got[0]["after"]["cost"] == 2.0
    assert got[1]["before"] is None


def test_findings_near_caps_at_fifty() -> None:
    after = _body(*[_v(f"v{i:03d}", ids=["c1"], cost=1.0) for i in range(53)])
    got, truncated = findings_near(_body(), after, MOVED)
    assert len(got) == 50 and truncated == 3 and got[0]["id"] == "v000"


def _event(seq: int, *findings: dict) -> dict:
    return {"seq": seq, "t": f"t{seq}", "event": "person_move", "via": "kicad", "actor": "human",
            "ids": ["c1"], "refs": ["C1"], "findings": list(findings)}  # fmt: skip


def _f(vid: str, before: Any, after: Any, tier: str = "SOFT") -> dict:
    return {"id": vid, "rule": "R-1", "tier": tier, "ids": ["c1"], "refs": ["C1"], "at_mm": None,
            "before": before, "after": after}  # fmt: skip


def test_rows_go_against_only() -> None:
    c = lambda x: {"measured": 1, "cost": x}  # noqa: E731
    h = lambda x: {"measured": 1, "magnitude_mm": x}  # noqa: E731
    events = [
        _event(
            2, _f("worse", c(1), c(2)), _f("same", c(1), c(1)),
            _f("better", c(2), c(1)), _f("gone", c(1), None),
        ),
        _event(3, _f("hard", h(0.1), h(0.3), "HARD"), _f("late", None, c(1)), _f("late2", None, c(1))),
        _event(4, _f("late", None, c(1)), _f("worse", None, c(3))),
    ]  # fmt: skip
    got = rows([("20260101T000000-a", events)])
    ids = [r["id"] for r in got]
    # newest first; "worse" at seq 4 was seen at seq 2, so it reappeared
    assert ids == [
        "20260101T000000-a:4:worse", "20260101T000000-a:4:late",
        "20260101T000000-a:3:late2", "20260101T000000-a:3:late",
        "20260101T000000-a:3:hard", "20260101T000000-a:2:worse",
    ]  # fmt: skip
    kinds = {r["id"].split(":", 1)[1]: r["kind"] for r in got}
    assert kinds["4:worse"] == "reappeared" and kinds["4:late"] == "reappeared"
    assert kinds["3:late"] == "new" and kinds["2:worse"] == "worse" and kinds["3:hard"] == "worse"
    assert all(r["heuristic"] is True and r["answer"] is None for r in got)


def test_a_new_finding_in_another_file_is_new_again() -> None:
    c = {"measured": 1, "cost": 1}
    files = [("b", [_event(2, _f("x", None, c))]), ("a", [_event(2, _f("x", None, c))])]
    assert {r["kind"] for r in rows(files)} == {"new"}


def test_answers_and_counts_by_rule_are_byte_stable() -> None:
    c = {"measured": 1, "cost": 1}
    ans = {"event": "correction_answer", "by": "A"}
    events = [
        _event(2, _f("x", None, c), _f("y", None, c), _f("z", c, c)),
        {"seq": 3, "event": "correction_answer", "row": "s:2:x", "answer": "later", "by": "A"},
        {**ans, "seq": 4, "row": "s:2:x", "answer": "special", "entries": ["e"]},
        {**ans, "seq": 5, "row": "s:2:y", "answer": "rule_wrong", "refused": "hard"},
    ]  # fmt: skip
    got, near = scan([("s", events)])
    by_id = {r["id"]: r["answer"] for r in got}
    assert by_id["s:2:x"] == {"answer": "special", "by": "A", "t": None, "entries": ["e"]}
    assert by_id["s:2:y"]["refused"] == "hard"
    out = by_rule(got, near)
    assert out == {"R-1": {"near": 1, "against": 2, "rule_wrong": 1, "special": 1, "later": 0, "open": 0}}
    assert report_json(out) == report_json(by_rule(scan([("s", events)])[0], scan([("s", events)])[1]))
