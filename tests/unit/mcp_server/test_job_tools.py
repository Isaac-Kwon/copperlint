"""Waiting for jobs, cancelling them, the placer's time cap and mode, and the compact lint summary."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from conftest import Env, MakeEnv
from mcp_fakes import default_parts

from copperlint.mcp import schemas

RUNNING: dict[str, Any] = {
    "job": "job-1",
    "kind": "place",
    "status": "running",
    "progress": {
        "stage": "initial",
        "stage_index": 2,
        "stages": 5,
        "candidates_used": 10,
        "candidates_max": 100,
        "elapsed_s": 1.5,
    },
}
LEGALISE = {**RUNNING, "progress": {**RUNNING["progress"], "stage": "legalise", "stage_index": 3}}
DONE = {"job": "job-1", "kind": "place", "status": "done", "result": {"applied": True}}


def test_schemas_of_the_new_arguments() -> None:
    props = schemas.BY_NAME["get_job"].input["properties"]
    assert (
        props["wait_s"]["minimum"] == 0
        and props["wait_s"]["maximum"] == 60
        and props["wait_s"]["default"] == 0
    )
    rp = schemas.BY_NAME["run_placer"].input
    assert "mode" not in rp.get("required", []) and rp["properties"]["time_cap_s"]["maximum"] == 600
    assert rp["properties"]["time_cap_s"]["minimum"] == 1 and rp["properties"]["time_cap_s"]["default"] == 120
    assert schemas.BY_NAME["cancel_job"].input["required"] == ["job"]
    assert schemas.BY_NAME["get_lint_report"].input["properties"]["view"]["enum"] == ["full", "summary"]
    prog = schemas.BY_NAME["get_job"].output["properties"]["progress"]["properties"]
    assert set(prog) == {"stage", "stage_index", "stages", "candidates_used", "candidates_max", "elapsed_s"}


def test_wait_s_is_bounded(make_env: MakeEnv) -> None:
    e = make_env()
    c = e.client()
    e.open_board(c)
    c.err("get_job", "invalid_arguments", job="job-1", wait_s=61)
    c.err("get_job", "invalid_arguments", job="job-1", wait_s=-1)
    c.err("run_placer", "invalid_arguments", time_cap_s=0)
    c.err("run_placer", "invalid_arguments", time_cap_s=601)


def test_get_job_returns_at_once_when_nothing_to_wait_for(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    t0 = time.monotonic()
    assert c.ok("get_job", job="job-1", wait_s=30)["status"] == "done"
    assert time.monotonic() - t0 < 5


def test_get_job_wait_returns_when_the_stage_changes_and_shows_progress(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    env.board.job_script = [RUNNING, RUNNING, LEGALISE, DONE]
    t0 = time.monotonic()
    out = c.ok("get_job", job="job-1", wait_s=30)
    assert out["status"] == "running" and out["progress"]["stage"] == "legalise"
    assert out["progress"]["stage_index"] == 3 and out["progress"]["stages"] == 5
    assert time.monotonic() - t0 < 10
    assert c.ok("get_job", job="job-1", wait_s=30)["status"] == "done"


def test_get_job_wait_gives_up_at_the_time(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    env.board.job_script = [RUNNING]
    t0 = time.monotonic()
    out = c.ok("get_job", job="job-1", wait_s=1)
    dt = time.monotonic() - t0
    assert out["status"] == "running" and 0.9 <= dt < 5


def test_cancel_job(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    out = c.ok("cancel_job", job="job-1")
    assert out["status"] == "cancelled" and out["result"] == {"applied": False}
    assert env.board.cancelled == ["job-1"]


def _wait_in_thread(c: Any, **args: Any) -> tuple[threading.Thread, dict[str, Any]]:
    box: dict[str, Any] = {}

    def run() -> None:
        t0 = time.monotonic()
        box["out"] = c.ok("get_job", job="job-1", **args)
        box["s"] = time.monotonic() - t0

    th = threading.Thread(target=run)
    th.start()
    time.sleep(0.6)  # the wait has started and holds the session's one running call
    return th, box


def test_cancel_job_behind_a_long_wait_goes_through_and_ends_the_wait(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    env.board.job_script = [RUNNING]
    th, box = _wait_in_thread(c, wait_s=60)
    t0 = time.monotonic()
    out = c.ok("cancel_job", job="job-1")
    assert out["status"] == "cancelled" and time.monotonic() - t0 < 8
    th.join(10)
    assert not th.is_alive() and box["s"] < 10  # the wait gave way to the queued call, not after 60 s
    assert box["out"]["status"] == "running"
    assert env.board.cancelled == ["job-1"]


def test_get_job_wait_gives_way_to_any_queued_call(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    env.board.job_script = [RUNNING]
    th, box = _wait_in_thread(c, wait_s=60)
    assert c.ok("get_board_summary")["mode"]
    th.join(10)
    assert not th.is_alive() and box["s"] < 10


def test_get_job_wait_ends_when_its_call_is_cancelled(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    env.board.job_script = [RUNNING]
    th, box = _wait_in_thread(c, wait_s=60)
    wait_id = c.next_id - 1  # the id of the waiting call
    c.http("POST", {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": wait_id}})
    th.join(10)
    assert not th.is_alive() and box["s"] < 10


def test_run_placer_default_cap_explicit_cap_and_chosen_mode(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    out = c.ok("run_placer", mode="improve")
    assert (
        out["mode"] == "improve" and out["time_cap_s"] == 120 and out["mode_reason"] == "given by the caller"
    )
    assert env.board.placer_calls[-1][:1] == ("improve",) and env.board.placer_calls[-1][3] == 120.0
    out = c.ok("run_placer", time_cap_s=30)
    assert env.board.placer_calls[-1][0] is None and env.board.placer_calls[-1][3] == 30.0
    assert out["mode"] == "scratch" and "outside the board outline" in out["mode_reason"]


def _overview(c: Any, **args: Any) -> dict[str, Any]:
    out = c.ok("get_lint_report", view="summary", **args)
    assert out["violations"] == [] and out["page"]["next_cursor"] is None
    return out


def test_summary_view_is_small_and_deterministic_on_a_big_board(make_env: MakeEnv) -> None:
    e = make_env(parts=lambda: default_parts(n_caps=70))
    c = e.client()
    e.open_board(c)
    a = c.rpc("tools/call", {"name": "get_lint_report", "arguments": {"view": "summary"}}).body
    b = c.rpc("tools/call", {"name": "get_lint_report", "arguments": {"view": "summary"}}).body
    ra, rb = json.loads(a), json.loads(b)
    assert ra.pop("id") != rb.pop("id") and ra == rb
    out = _overview(c)
    assert len(json.dumps(out, separators=(",", ":"), sort_keys=True)) < 1000
    ov = out["overview"]
    assert ov["findings"] == out["page"]["total"] == 72
    assert ov["by_tier"]["HARD"]["total"] == ov["hard"] == 2
    assert ov["by_tier"]["HARD"]["rules"]["HARD-OVERLAP"] == 2
    assert ov["by_tier"]["SOFT"]["total"] == 70
    assert 1 <= len(ov["top_parts"]) <= 10
    counts = [p["findings"] for p in ov["top_parts"]]
    assert counts == sorted(counts, reverse=True)
    assert set(ov["hard_outline"]) == {"count", "refs"}


def test_summary_view_follows_filters(make_env: MakeEnv) -> None:
    e = make_env(parts=lambda: default_parts(n_caps=70))
    c = e.client()
    e.open_board(c)
    ov = _overview(c, tier="HARD")["overview"]
    assert ov["findings"] == 2 and ov["by_tier"]["SOFT"]["total"] == 0


def test_a_cursor_with_a_filter_says_to_start_again(make_env: MakeEnv) -> None:
    e = make_env(parts=lambda: default_parts(n_caps=70))
    c = e.client()
    e.open_board(c)
    cur = c.ok("get_lint_report", top=20)["page"]["next_cursor"]
    for extra in (
        {"rule": ["HARD-OVERLAP"]},
        {"top": 3},
    ):
        err = c.err("get_lint_report", "invalid_arguments", cursor=cur, **extra)
        assert "start again without the cursor" in err["message"]
    assert c.ok("get_lint_report", cursor=cur)["page"]["total"] == 72
    # the same query sent again with its cursor (a client that repeats its arguments) is fine
    again = c.ok("get_lint_report", cursor=cur, top=20, include_ids=False, rule=[])
    assert again["page"]["total"] == 72
    # arguments that are not filters never count as a change: view, since_hash, session
    for extra in ({"view": "summary"}, {"since_hash": "sha256:" + "0" * 64}, {"view": "full", "top": 20}):
        assert c.ok("get_lint_report", cursor=cur, **extra)["page"]["total"] == 72
