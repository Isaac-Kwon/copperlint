"""Correction capture over a real board session: a person's move in KiCad is logged with the findings near
it; rows and one-click answers stay in the board's session logs; only the window may ask or answer."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.errors import ServiceError

from .test_window_tools import Window, win

__all__ = ["win"]

WHO = "A. Designer"


def _lines(w: Window, event: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in (w.run.daemon.paths.data_dir / "sessions").glob("*/*.jsonl"):
        out += [r for r in map(json.loads, p.read_text(encoding="utf-8").splitlines()) if r["event"] == event]
    return out


def _move_until_rows(w: Window) -> dict[str, Any]:
    for fp in w.backend.footprints():
        if fp.locked:
            continue
        w.backend.user_edit(fp.uuid, x=fp.x + 6_000_000)
        end = time.monotonic() + 3
        while time.monotonic() < end:
            got = w.get("/corrections").json()
            if got["rows"]:
                return got
            time.sleep(0.2)
    raise AssertionError("no correction row appeared")


def test_a_move_in_kicad_makes_a_row_and_only_the_window_may_read_it(win: Window) -> None:
    assert win.get("/corrections").json()["rows"] == []
    got = _move_until_rows(win)
    row = got["rows"][0]
    assert row["heuristic"] is True and row["answer"] is None and row["id"].count(":") >= 2
    assert got["by_rule"][row["rule"]]["against"] >= 1 and got["files"] == 1 and got["truncated"] is False
    ev = _lines(win, "person_move")
    assert (
        ev and ev[0]["via"] == "kicad" and ev[0]["findings"] and ev[0]["hash_before"] != ev[0]["hash_after"]
    )
    token = win.run.request("GET", win.url("/corrections"))  # the daemon token alone (an MCP caller)
    assert token.status == 403
    assert (
        win.agent_post("/corrections/answer", {"row": row["id"], "answer": "later", "by": WHO}).status == 403
    )


def test_answers_are_checked_and_later_writes_nothing(win: Window) -> None:
    rid = _move_until_rows(win)["rows"][0]["id"]
    sig = win.intent.read_bytes() if win.intent.exists() else None
    bad = win.post("/corrections/answer", {"row": rid, "answer": "maybe", "by": WHO})
    assert bad.status == 400 and bad.json()["error"]["code"] == "invalid_arguments"
    miss = win.post("/corrections/answer", {"row": "x:1:y", "answer": "later", "by": WHO})
    assert miss.status == 404 and miss.json()["error"]["code"] == "not_found"
    assert win.post("/corrections/answer", {"row": rid, "answer": "later", "by": WHO}).status == 200
    assert (
        win.post("/corrections/answer", {"row": rid, "answer": "later", "by": WHO}).status == 200
    )  # replaceable
    assert (win.intent.read_bytes() if win.intent.exists() else None) == sig
    row = next(r for r in win.get("/corrections").json()["rows"] if r["id"] == rid)
    assert row["answer"]["answer"] == "later"
    assert win.get("/corrections").json()["by_rule"][row["rule"]]["later"] == 1


def test_special_case_keeps_the_moved_part_near_and_is_answered_once(win: Window) -> None:
    rows = _move_until_rows(win)["rows"]
    row = next((r for r in rows if r["moved_ids"]), None)
    assert row is not None
    r = win.post("/corrections/answer", {"row": row["id"], "answer": "special", "by": WHO})
    assert r.status == 200, r.body
    out = r.json()
    assert len(out["entries"]) == len(row["moved_ids"]) and "refused" not in out
    assert all(e.startswith("constraints/") for e in out["entries"])
    assert _lines(win, "intent_part") and _lines(win, "correction_answer")[0]["entries"] == out["entries"]
    again = win.post("/corrections/answer", {"row": row["id"], "answer": "rule_wrong", "by": WHO})
    assert again.status == 409 and again.json()["error"]["code"] == "already_answered"


def test_rule_wrong_waives_a_soft_row_or_refuses_without_writing(win: Window) -> None:
    rows = _move_until_rows(win)["rows"]
    for row in rows:
        r = win.post("/corrections/answer", {"row": row["id"], "answer": "rule_wrong", "by": WHO})
        assert r.status == 200, r.body
        out = r.json()
        if row["tier"] == "HARD":
            assert out["refused"] == "hard" and "allowable" in out
        else:
            assert bool(out.get("entries")) != bool(out.get("refused"))  # one or the other, never both
        assert _lines(win, "correction_answer")[-1]["row"] == row["id"]


def test_a_hand_apply_is_logged_and_an_agent_apply_is_not(tmp_path: Path) -> None:
    from .hand_support import AGENT, LEAF, PERSON, draft, hand_session, members, state_hash

    s, _backend, _board = hand_session(tmp_path)
    try:
        log = s._log  # pyright: ignore[reportPrivateUsage]
        assert log is not None
        keys = [r["key"] for r in members(s)]
        s.hand_apply(LEAF, draft(s, keys), state_hash(s), PERSON)
        events = [json.loads(x) for x in log.path.read_text(encoding="utf-8").splitlines()]
        moves = [e for e in events if e["event"] == "person_move"]
        assert (
            moves and moves[0]["via"] == "hand" and moves[0]["findings"] and set(moves[0]["ids"]) <= set(keys)
        )
        rows = s.corrections()["rows"]
        assert all(r["via"] == "hand" for r in rows)
        # a coding agent's commit makes none
        n = len(moves)
        with pytest.raises(ServiceError):  # the group is the person's: an agent's step is refused, logs none
            s.apply(
                [{"tool": "move_to", "args": {"id": keys[0], "x_mm": 5, "y_mm": 5, "rot_deg": 0}}],
                None,
                None,
                True,
                AGENT,
            )
        again = [json.loads(x) for x in log.path.read_text(encoding="utf-8").splitlines()]
        assert len([e for e in again if e["event"] == "person_move"]) == n
    finally:
        s.close()


def test_a_refused_answer_is_not_an_answer_and_a_double_click_writes_one_entry(win: Window) -> None:
    from concurrent.futures import ThreadPoolExecutor

    rows = _move_until_rows(win)["rows"]
    hard = next((r for r in rows if r["tier"] == "HARD"), None)
    if hard is not None:
        assert (
            win.post("/corrections/answer", {"row": hard["id"], "answer": "rule_wrong", "by": WHO}).status
            == 200
        )
        again = win.post("/corrections/answer", {"row": hard["id"], "answer": "later", "by": WHO})
        assert again.status == 200
    row = next(r for r in rows if r["moved_ids"] and r["id"] != (hard or {}).get("id"))
    body = {"row": row["id"], "answer": "special", "by": WHO}
    with ThreadPoolExecutor(2) as ex:
        got = list(ex.map(lambda _: win.post("/corrections/answer", body).status, range(2)))
    assert sorted(got) == [200, 409]
    assert len(_lines(win, "intent_part")) == len(row["moved_ids"])


def test_a_failing_capture_never_fails_the_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from copperlint.intent import corrections

    from .hand_support import LEAF, PERSON, draft, hand_session, members, state_hash

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("capture broke")

    monkeypatch.setattr(corrections, "findings_near", boom)
    s, _backend, _board = hand_session(tmp_path)
    try:
        keys = [r["key"] for r in members(s)]
        out = s.hand_apply(LEAF, draft(s, keys), state_hash(s), PERSON)
        assert out["applied"] is True
    finally:
        s.close()


def test_special_answer_that_fails_midway_records_what_it_wrote_and_is_not_repeated(
    win: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    from copperlint.daemon import api, intent_ui

    row = next(r for r in _move_until_rows(win)["rows"] if r["moved_ids"])
    real_rows = api._corrections_of  # noqa: SLF001

    def two_parts(sess: Any, limit: int = 500) -> dict[str, Any]:
        out = real_rows(sess, limit=limit)
        for r in out["rows"]:
            r["moved_ids"] = [*r["moved_ids"], *r["moved_ids"]]
        return out

    real_entry = intent_ui.part_entry
    calls: list[int] = []

    def flaky(*a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise ServiceError("intent_refused", "second part refused")
        return real_entry(*a, **k)

    monkeypatch.setattr(api, "_corrections_of", two_parts)
    monkeypatch.setattr(intent_ui, "part_entry", flaky)
    body = {"row": row["id"], "answer": "special", "by": WHO}
    first = win.post("/corrections/answer", body)
    assert first.status == 200, first.body
    out = first.json()
    assert out["refused"] == "intent_refused" and len(out["entries"]) == 1
    assert _lines(win, "correction_answer")[0]["entries"] == out["entries"]
    written = len(_lines(win, "intent_part"))
    again = win.post("/corrections/answer", body)
    assert again.status == 409 and again.json()["error"]["code"] == "already_answered"
    assert len(_lines(win, "intent_part")) == written


def _answered_special(win: Window) -> tuple[dict[str, Any], dict[str, Any]]:
    row = next(r for r in _move_until_rows(win)["rows"] if r["moved_ids"])
    r = win.post("/corrections/answer", {"row": row["id"], "answer": "special", "by": WHO})
    assert r.status == 200 and r.json()["entries"], r.body
    return row, r.json()


def _approval_log(w: Window) -> list[dict[str, Any]]:
    p = w.intent.with_suffix(".approvals.jsonl")
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def test_undo_takes_back_the_entries_once_and_reopens_the_row(win: Window) -> None:
    from copperlint.intent.approval import check_log, verify_log

    row, out = _answered_special(win)
    entries = out["entries"]
    bad = win.post("/corrections/undo", {"row": row["id"], "by": "ai-planner"})
    assert bad.status == 400 and bad.json()["error"]["code"] == "invalid_arguments"
    r = win.post("/corrections/undo", {"row": row["id"], "by": WHO})
    assert r.status == 200, r.body
    assert r.json()["removed"] == entries and r.json()["gone"] == []
    text = win.intent.read_text(encoding="utf-8")
    assert not any(e.split("/", 1)[1] in text for e in entries)
    recs = _approval_log(win)
    assert [x["entry"] for x in recs if x.get("action") == "undo"] == entries
    assert verify_log(recs) == []
    import yaml

    assert check_log(yaml.safe_load(text), recs) == []
    ev = _lines(win, "correction_undo")
    assert len(ev) == 1 and ev[0]["row"] == row["id"] and ev[0]["entries"] == entries
    got = win.get("/corrections").json()
    now = next(x for x in got["rows"] if x["id"] == row["id"])
    assert now["answer"] is None and now["undone"]["by"] == WHO and now["undone"]["entries"] == entries
    assert got["by_rule"][row["rule"]]["special"] == 0
    again = win.post("/corrections/undo", {"row": row["id"], "by": WHO})
    assert again.status == 409 and again.json()["error"]["code"] == "nothing_to_undo"
    assert len([x for x in _approval_log(win) if x.get("action") == "undo"]) == len(entries)
    assert win.post("/corrections/answer", {"row": row["id"], "answer": "later", "by": WHO}).status == 200


def test_undo_refuses_unknown_unanswered_and_changed(win: Window) -> None:
    row, out = _answered_special(win)
    miss = win.post("/corrections/undo", {"row": "x:1:y", "by": WHO})
    assert miss.status == 404 and miss.json()["error"]["code"] == "not_found"
    other = next((r for r in win.get("/corrections").json()["rows"] if r["id"] != row["id"]), None)
    if other is not None:
        assert win.post("/corrections/undo", {"row": other["id"], "by": WHO}).status == 409
    before = win.intent.read_text(encoding="utf-8")
    win.intent.write_text(before.replace("max_mm:", "max_mm: 0.5 #", 1), encoding="utf-8")
    changed = win.intent.read_text(encoding="utf-8")
    r = win.post("/corrections/undo", {"row": row["id"], "by": WHO})
    if changed != before:
        assert r.status == 409 and r.json()["error"]["code"] in ("entry_changed", "intent_refused")
        assert win.intent.read_text(encoding="utf-8") == changed
        assert not [x for x in _approval_log(win) if x.get("action") == "undo"]


def test_undo_is_window_only(win: Window) -> None:
    row, _ = _answered_special(win)
    sig = win.intent.read_bytes()
    assert win.agent_post("/corrections/undo", {"row": row["id"], "by": WHO}).status == 403
    assert win.intent.read_bytes() == sig


def test_the_token_does_not_read_person_moves_from_the_log(win: Window) -> None:
    rid = _move_until_rows(win)["rows"][0]["id"]
    assert win.post("/corrections/answer", {"row": rid, "answer": "later", "by": WHO}).status == 200
    seen = {e["event"] for e in win.get("/log").json()["events"]}
    assert {"person_move", "correction_answer"} <= seen  # the window sees them
    got = win.run.request("GET", win.url("/log"))  # the daemon token alone
    assert got.status == 200
    kinds = {e["event"] for e in got.json()["events"]}
    assert kinds and not kinds & {"person_move", "correction_answer", "correction_undo"}
    # hidden events never hide the ones after them: a page of one still returns a visible event
    tail = win.run.request("GET", win.url("/log?limit=1&after_seq=0")).json()["events"]
    assert len(tail) == 1 and tail[0]["event"] not in ("person_move", "correction_answer")


def test_later_needs_a_person_name_too(win: Window) -> None:
    rid = _move_until_rows(win)["rows"][0]["id"]
    for who in ("policy:x", "claude", "x" * 300):
        r = win.post("/corrections/answer", {"row": rid, "answer": "later", "by": who})
        assert r.status == 400 and r.json()["error"]["code"] == "invalid_arguments"
    assert _lines(win, "correction_answer") == []


def test_the_answer_lock_is_one_per_session_and_shared_with_undo() -> None:
    from copperlint.daemon import api

    a, b = api._answer_lock("sess-a"), api._answer_lock("sess-b")  # noqa: SLF001
    assert a is api._answer_lock("sess-a") and a is not b  # noqa: SLF001
    with a:  # a stalled board A does not hold up board B
        assert b.acquire(blocking=False)
        b.release()
    import inspect

    assert "_answer_lock(m[" in inspect.getsource(api._correction_undo)  # noqa: SLF001
    from copperlint.mcp import tools

    assert "answer_lock(s.sid)" in inspect.getsource(tools.t_propose_intent)  # an agent proposal too
