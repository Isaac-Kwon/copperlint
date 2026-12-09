"""What an agent sees from a board session: the report equals the CLI lint, rules that did not judge say
so, decap assignments, apply validation and result fields, lock messages, speed-related reuse."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.jobs import JobRegistry
from copperlint.mcp.tools import _lint_summary  # pyright: ignore[reportPrivateUsage]
from copperlint.pipeline import lint_board
from copperlint.solver import actions as act

from .boards import FAST, ROOT, copy_board, offline_session

BOARDS = ROOT / "fixtures" / "boards"
AGENT = "agent:t"


def _session_on(tmp_path: Path, board: Path, **kw: Any) -> BoardSession:
    return BoardSession(
        "s9",
        "offline",
        emit=lambda _t, _d: None,
        data_dir=tmp_path / "data",
        tmp_dir=tmp_path / "run" / "tmp",
        options=FAST,
        board_path=board,
        job_registry=JobRegistry(),
        **kw,
    )


@pytest.mark.parametrize(
    "path",
    [
        "n0183to2k/n0183to2k.kicad_pcb",
        "i2c-moisture-sensor/i2c-moist-sensor.kicad_pcb",
        "hasp-switchplate/HASwitchPlate.kicad_pcb",
    ],
)
def test_session_report_equals_the_cli_lint_of_the_same_file(tmp_path: Path, path: str) -> None:
    board = tmp_path / "b" / Path(path).name
    board.parent.mkdir()
    shutil.copyfile(BOARDS / path, board)
    s = _session_on(tmp_path, board)
    try:
        session_body = s.report()["body"]
    finally:
        s.close()
    cli_body = lint_board(board).report["body"]
    assert json.dumps(session_body, sort_keys=True) == json.dumps(cli_body, sort_keys=True)


def test_a_decap_far_from_its_ic_is_named_unjudged_not_silently_zero() -> None:
    from copperlint.io.kicad_file.reader import load_board
    from copperlint.pipeline import default_ruleset, facts_from_fields, lint_model, load_fab, load_intent
    from copperlint.rules.builtin.prox_decap import serving
    from copperlint.solver.evaluate import Evaluator

    read = load_board(BOARDS / "n0183to2k" / "n0183to2k.kicad_pcb")
    static, intent, fab = read.static, load_intent(None), load_fab(None)
    facts = facts_from_fields(static, read.placement, read.routing, intent)
    rs = default_ruleset()
    ctx = Evaluator(static, read.placement, read.routing, intent, fab, rs, facts).context("PROX-DECAP")
    assert ctx is not None
    near = {r["cap"]: r for r in serving(static, read.placement, intent, ctx)}
    assert near and all(r["ic"] and "." in r["pin"] and r["status"] != "out_of_reach" for r in near.values())
    cap = next(iter(near))
    row = static.index[near[cap]["cap_id"]]
    far = read.placement.with_pose(row, x=int(read.placement.x[row]) + 60_000_000)
    moved = {r["cap"]: r for r in serving(static, far, intent, ctx)}
    assert moved[cap]["status"] == "out_of_reach" and moved[cap]["ic"].startswith("U")
    assert moved[cap]["distance_mm"] > 20
    rep = lint_model(static, far, read.routing, fab_doc=fab, intent_doc=intent, ruleset=rs)
    assert rep["body"]["summary"]["by_rule"]["PROX-DECAP"]["count"] == 0  # the rule does not judge it ...
    summary = _lint_summary(rep["body"], {})
    assert any(u["rule"] == "PROX-DECAP" and cap in u["refs"] for u in summary["unjudged"])  # ... and says so


def test_decap_serves_is_part_of_the_session_facts(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        rows = s.facts()["decap_serves"]
    finally:
        s.close()
    assert rows == sorted(rows, key=lambda r: (len(r["cap"]), r["cap"]))
    assert {"cap", "ic", "pin", "net", "distance_mm", "limit_mm", "status"} <= set(rows[0])


def test_summary_lists_clean_inactive_and_unjudged_rules_not_zero_rows(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        body = s.report()["body"]
        sm = _lint_summary(body, s.info())
    finally:
        s.close()
    assert all(r["count"] > 0 for r in sm["by_rule"].values())
    ran = {r for r, e in body["ruleset"]["rules"].items() if e["status"] == "ran"}
    assert set(sm["by_rule"]) | set(sm["clean_rules"]) == ran
    inactive = {r["rule"]: r["reason"] for r in sm["inactive_rules"]}
    assert inactive and all(inactive.values())
    assert not set(inactive) & ran


def test_an_apply_that_would_raise_hard_never_reaches_the_board(tmp_path: Path) -> None:
    s, _ev, board = offline_session(tmp_path)
    try:
        ref = next(c["ref"] for c in s.components() if not c["locked"] and c["ref"].startswith("C"))
        before = s.info()["state_hash"]
        n_cp = len(s.info()["checkpoints"])
        with pytest.raises(ServiceError) as exc:
            s.apply(
                [{"tool": "move_to", "args": {"ref": ref, "x_mm": 900.0, "y_mm": 900.0}}],
                None,
                None,
                False,
                AGENT,
            )
        assert exc.value.code == "would_raise_hard"
        details = exc.value.details or {}
        assert details["hard_after"] > details["hard_before"]
        assert s.info()["state_hash"] == before and len(s.info()["checkpoints"]) == n_cp
        assert s.info().get("txn") is None
        out = s.apply(
            [{"tool": "move_to", "args": {"ref": ref, "x_mm": 900.0, "y_mm": 900.0}}],
            None,
            None,
            False,
            AGENT,
            allow_hard_increase=True,
        )
        assert out["applied"] is False and out["txn_state"] == "rolled_back"
        assert out["state_hash_after"] == before and out["score_after"] == out["score_before"]
        assert out["predicted"]["score"]["hard"] > out["score_before"]["hard"]
        assert out["prediction_matched"] is False
    finally:
        s.close()
    assert board.exists()


def test_a_good_apply_reports_the_applied_state_and_the_prediction(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        ref = next(c["ref"] for c in s.components() if not c["locked"] and c["ref"].startswith("C"))
        act_ = [{"tool": "nudge", "args": {"ref": ref, "dx_mm": 0.5, "dy_mm": 0.0}}]
        out = s.apply(act_, None, None, False, AGENT, allow_hard_increase=True)
        assert out["applied"] is True and out["txn_state"] == "committed"
        assert out["state_hash_after"] == s.info()["state_hash"] == out["predicted"]["state_hash"]
        assert out["score_after"] == out["predicted"]["score"]
        # the evaluator of the apply is the session's evaluator now: the next preview does not rebuild it
        ev = s._evaluator  # pyright: ignore[reportPrivateUsage]
        assert ev is not None and ev[0] == s._state_hash(  # pyright: ignore[reportPrivateUsage]
            s._placement_of(s._live)  # pyright: ignore[reportPrivateUsage, reportArgumentType]
        )
        s.preview(act_, None, False)
        assert s._evaluator is ev  # pyright: ignore[reportPrivateUsage]
    finally:
        s.close()


def test_the_held_message_of_an_agent_lock_says_so(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        ref = next(c["ref"] for c in s.components() if not c["locked"])
        s.apply([{"tool": "lock", "args": {"ref": ref}}], None, None, False, AGENT)
        with pytest.raises(ServiceError) as exc:
            s.apply(
                [{"tool": "nudge", "args": {"ref": ref, "dx_mm": 1.0, "dy_mm": 0}}], None, None, False, AGENT
            )
        assert exc.value.code == "held"
        assert "lock action" in exc.value.message and "moved by the user" not in exc.value.message
    finally:
        s.close()


def test_place_adjacent_skips_the_legalise_search_when_a_site_is_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _ev, _board = offline_session(tmp_path)
    calls: list[int] = []
    orig = act._Ctx.search  # pyright: ignore[reportPrivateUsage]

    def counting(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        return orig(self, *a, **k)

    monkeypatch.setattr(act._Ctx, "search", counting)  # pyright: ignore[reportPrivateUsage]
    try:
        comps = {c["ref"]: c for c in s.components()}
        ic = next(r for r in comps if r.startswith("U"))
        # a cap on the IC's side: a through-hole cap beside a bottom IC would land its plated pads on the
        # bottom parts' pads (HARD-PAD-SHORT), so no site of it is free
        side = comps[ic]["side"]
        cap = next(
            r for r in comps if r.startswith("C") and not comps[r]["locked"] and comps[r]["side"] == side
        )
        out = s.preview([{"tool": "place_adjacent", "args": {"ref": cap, "target_ref": ic}}], None, True)
        assert out["resolved"][0]["error"] is None and not calls
    finally:
        s.close()


def test_copy_board_is_not_the_fixture(tmp_path: Path) -> None:
    assert copy_board(tmp_path) != BOARDS / "n0183to2k" / "n0183to2k.kicad_pcb"


def test_app_passes_the_intent_and_fab_of_an_offline_board_to_the_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from copperlint.daemon import cli

    seen: list[tuple[str, dict[str, Any]]] = []

    def fake_call(_info: Any, _method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        seen.append((path, body or {}))
        return {"session": "s1"} if path.endswith("/sessions") else {"opened": True}

    monkeypatch.setattr(cli, "ensure_daemon", lambda _paths: object())
    monkeypatch.setattr(cli.client, "call", fake_call)
    intent = tmp_path / "design_intent.yaml"
    intent.write_text("schema: copperlint/intent@0\n", encoding="utf-8")
    board = copy_board(tmp_path)
    ns = cli.argparse.Namespace(
        command="app", file=board, print_url=False, no_browser=False, intent=intent, fab="jlcpcb-2layer"
    )
    assert cli.run(ns) == 0
    body = seen[0][1]
    assert body["intent_path"] == str(intent.resolve()) and body["fab"] == "jlcpcb-2layer"
    assert body["mode"] == "offline" and seen[1] == ("/api/v1/window", {"session": "s1"})
    out = capsys.readouterr().out
    assert "opened the copperlint window (s1)" in out and "http" not in out
