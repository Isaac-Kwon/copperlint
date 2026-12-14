"""Offline sessions: the board file is only read, exports go to new folders, file changes are noticed;
report sessions are read only."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.jobs import JobRegistry
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import lint_board

from .boards import FAST, offline_session, wait_for
from .conftest import EXAMPLE_REPORT


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _nudge(ref: str) -> list[dict[str, Any]]:
    return [{"tool": "nudge", "args": {"ref": ref, "dx_mm": 1.25, "dy_mm": -0.5}}]


def test_export_never_writes_the_source_and_uses_a_new_folder_each_time(tmp_path: Path) -> None:
    s, _ev, board = offline_session(tmp_path)
    try:
        sha, mtime = _sha(board), board.stat().st_mtime_ns
        listing = sorted(os.listdir(board.parent))
        s.apply(_nudge("C1"), None, None, True, "agent:t")
        first = Path(s.export_copy(None)["path"])
        second = Path(s.export_copy(None)["path"])
        assert first.parent != second.parent
        assert first.parent.parent == board.parent / "copperlint-out"
        assert _sha(board) == sha and board.stat().st_mtime_ns == mtime
        assert sorted(os.listdir(board.parent)) == sorted([*listing, "copperlint-out"])
        with pytest.raises(ServiceError) as exc:
            s.export_copy(board.parent)
        assert exc.value.code == "unsafe_path"
        busy = tmp_path / "not-empty"
        busy.mkdir()
        (busy / "x").write_text("x")
        with pytest.raises(ServiceError) as exc:
            s.export_copy(busy)
        assert exc.value.code == "unsafe_path"
    finally:
        s.close()


def test_offline_agent_loop_export_lints_like_the_session(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        out = s.apply(_nudge("C1") + _nudge("R1"), "two moves", s.info()["state_hash"], True, "agent:t")
        assert out["committed"]
        exported = s.export_copy(tmp_path / "out")
        assert sorted(exported["moved_refs"]) == sorted(out["step"]["moved_refs"])
        copy = Path(exported["path"])
        session_body = json.dumps(s.report()["body"], sort_keys=True)
        assert json.dumps(lint_board(copy).report["body"], sort_keys=True) == session_body
        assert parse_board(copy.read_text(encoding="utf-8")).static.origin == s._static.origin  # pyright: ignore[reportPrivateUsage]
    finally:
        s.close()


def test_file_change_is_noticed_and_reload_discards_moves(tmp_path: Path) -> None:
    s, ev, board = offline_session(tmp_path)
    try:
        start = s.info()["state_hash"]
        s.apply(_nudge("C1"), None, None, True, "agent:t")
        assert s.info()["state_hash"] != start
        time.sleep(0.05)
        board.write_text(board.read_text(encoding="utf-8") + "\n", encoding="utf-8", newline="")
        wait_for(lambda: ev.of("file_changed"), timeout=3.0)
        assert s.info()["base_file_changed"]
        with pytest.raises(ServiceError):
            s.reload(False)
        s.reload(True)
        assert s.info()["state_hash"] == start
        assert not s.info()["base_file_changed"]
    finally:
        s.close()


def test_offline_lock_is_a_session_hold(tmp_path: Path) -> None:
    s, ev, _board = offline_session(tmp_path)
    try:
        cid = next(c["id"] for c in s.components() if c["ref"] == "C1")
        out = s.lock([cid], "human:ui")
        assert out["held_refs"] == ["C1"]
        assert ev.of("assembly")[-1]["holds"] is True
        seen = len(ev.of("assembly"))
        with pytest.raises(ServiceError) as exc:
            s.apply(_nudge("C1"), None, None, True, "agent:t")
        assert exc.value.code == "held"
        s.release_hold([cid])
        assert len(ev.of("assembly")) == seen + 1
        assert s.apply(_nudge("C1"), None, None, True, "agent:t")["committed"]
    finally:
        s.close()


def test_stale_state_and_preview(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        start = s.info()["state_hash"]
        pv = s.preview(_nudge("C1"), start, False)
        assert pv["state_hash_before"] == start and pv["resolved"][0]["moves"][0]["ref"] == "C1"
        assert s.info()["state_hash"] == start  # a preview changes nothing
        s.apply(_nudge("C1"), None, start, True, "agent:t")
        with pytest.raises(ServiceError) as exc:
            s.apply(_nudge("C1"), None, start, True, "agent:t")
        assert exc.value.code == "stale_state"
        with pytest.raises(ServiceError) as exc:
            s.apply([{"tool": "flip", "args": {"ref": "C1"}}], None, None, False, "agent:t")
        assert exc.value.code == "flip_unsupported"
    finally:
        s.close()


def test_report_sessions_are_read_only(tmp_path: Path) -> None:
    s = BoardSession("s3", "report", report_path=EXAMPLE_REPORT, options=FAST, job_registry=JobRegistry())
    try:
        assert s.report()["body"]["violations"] is not None
        assert s.info()["mode"] == "report"
        for call in (
            lambda: s.apply(_nudge("C1"), None, None, False, "agent:t"),
            lambda: s.begin("x", "agent:t"),
            lambda: s.lock(["x"], "human:ui"),
            lambda: s.components(),
        ):
            with pytest.raises(ServiceError) as exc:
                call()
            assert exc.value.code == "read_only"
    finally:
        s.close()


def test_agent_steps_never_rewrite_an_approved_intent_file(tmp_path: Path) -> None:
    s, _ev, board = offline_session(tmp_path)
    intent = board.parent / "copperlint" / "design_intent.yaml"
    intent.parent.mkdir()
    intent.write_text(
        "schema: copperlint/intent@1\nproject: t\nrules:\n  HARD-OVERLAP:\n    status: approved\n"
        "    params: {exempt_pairs: 'C1|C2'}\n",
        encoding="utf-8",
    )
    try:
        before = _sha(intent)
        s.apply(_nudge("C1"), None, None, True, "agent:t")
        s.export_copy(None)
        s.lint_now()
        assert _sha(intent) == before
    finally:
        s.close()


def test_an_intent_file_created_after_the_session_started_is_adopted(tmp_path: Path) -> None:
    s, ev, board = offline_session(tmp_path)
    intent = board.parent / "copperlint" / "design_intent.yaml"
    try:
        assert not ev.of("file_changed")
        intent.parent.mkdir()
        doc = "schema: copperlint/intent@0\nproject: {name: t}\nattestations: []\n"
        intent.write_text(doc, encoding="utf-8")
        wait_for(lambda: [e for e in ev.of("file_changed") if e.get("path_kind") == "intent"], timeout=3.0)
    finally:
        s.close()


def test_clear_the_board_refuses_report_sessions_and_writes_only_the_session_copy_offline(
    tmp_path: Path,
) -> None:
    r = BoardSession("s4", "report", report_path=EXAMPLE_REPORT, options=FAST, job_registry=JobRegistry())
    try:
        with pytest.raises(ServiceError) as exc:
            r.clear_board([], "human:ui")
        assert exc.value.code == "read_only"
    finally:
        r.close()
    s, _ev, board = offline_session(tmp_path)
    try:
        sha = _sha(board)
        out = s.clear_board([], "human:ui")
        assert out["committed"] and out["expected_hard_rise"] and out["hard_after"] > out["hard_before"]
        assert len(out["moved"]) > 0
        assert _sha(board) == sha  # the user's board file is never written
        assert Path(s.export_copy(None)["path"]).is_file()
    finally:
        s.close()


def test_board_meta_adds_intent_shapes_only_when_asked(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        plain = s.board_meta("both")
        assert "intent_shapes" not in plain
        asked = s.board_meta("both", "intent")
        assert asked.pop("intent_shapes") == [] and asked == plain
    finally:
        s.close()
