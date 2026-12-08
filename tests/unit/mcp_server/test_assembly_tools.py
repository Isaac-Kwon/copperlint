"""The assembly MCP tools over a real offline board session: valid calls, one bad argument each, the plan
round trip and the hand-off between two MCP sessions."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from assembly_support import FAST_PARAMS, stripped_text
from conftest import McpClient

from copperlint.daemon.board import create_session
from copperlint.daemon.runtime import Config, Paths
from copperlint.daemon.server import DaemonServer
from copperlint.daemon.service import Daemon
from copperlint.mcp import schemas

BOARD = Path(__file__).resolve().parents[3] / "fixtures" / "boards" / "i2c-moisture-sensor"


@dataclass
class Ctx:
    server: DaemonServer
    token: str
    c: McpClient
    sid: str
    board: Path


def _make_ctx(tmp_path: Path, config: Config) -> Iterator[Ctx]:
    src = next(BOARD.glob("*.kicad_pcb"))
    board = tmp_path / "board" / "b.kicad_pcb"
    board.parent.mkdir()
    board.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    paths = Paths(tmp_path / "run", tmp_path / "data", tmp_path / "config.toml")
    daemon = Daemon(paths, config, instance_id=secrets.token_hex(4), session_factory=create_session)
    token = secrets.token_urlsafe(32)
    server = DaemonServer(daemon, token)
    thread = server.start_in_thread()
    c = McpClient(server.port, token)
    c.initialize()
    sid = c.ok("open_session", mode="offline", board_path=str(board))["session"]
    try:
        yield Ctx(server, token, c, sid, board)
    finally:
        daemon.request_shutdown()
        thread.join(15)


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[Ctx]:
    yield from _make_ctx(tmp_path, Config())


@pytest.fixture
def small_budget(tmp_path: Path) -> Iterator[Ctx]:
    yield from _make_ctx(tmp_path, Config(mcp_max_steps_per_session=3))


def test_an_auto_run_counts_every_step_against_the_session_budget(small_budget: Ctx) -> None:
    c, sid = small_budget.c, small_budget.sid
    c.ok("propose_assembly", session=sid, start="proposal", ops=[FAST_PARAMS])
    out = c.ok("assembly_step", session=sid, answer="auto", max_steps=500, wait_s=55)
    assert out["auto"]["steps"] == 3  # capped to what the session had left
    c.err("assembly_step", "budget_exhausted", session=sid, answer="auto", max_steps=5)


def test_each_new_tool_works_and_rejects_one_bad_argument(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    c.err("get_assembly", "no_plan", session=sid, kind="summary")
    assert c.ok("get_assembly", session=sid)["blocked"] == "no_plan"
    c.err("get_assembly", "invalid_arguments", session=sid, kind="cluster")
    c.err("get_assembly", "invalid_arguments", session=sid, kind="nope")
    out = c.ok("propose_assembly", session=sid, start="proposal", ops=[FAST_PARAMS])
    assert out["written"] and out["plan_hash_after"].startswith("sha256:")
    c.err("propose_assembly", "invalid_arguments", session=sid, ops=[{"op": "review", "state": "reviewed"}])
    c.err("propose_assembly", "invalid_arguments", session=sid)
    card = c.ok("get_assembly", session=sid, kind="card")
    assert card["status"] == "ready" and len(str(card)) < 3000
    c.err("assembly_step", "invalid_arguments", session=sid, answer="choose", step_id=card["step_id"])
    c.err("assembly_step", "invalid_arguments", session=sid, answer="accept")
    res = c.ok("assembly_step", session=sid, answer="accept", step_id=card["step_id"])
    assert res["result"] == "committed" and res["card"]["step_id"] != card["step_id"]
    c.err("assembly_step", "stale_step", session=sid, answer="accept", step_id=card["step_id"])
    plan = c.ok("get_assembly", session=sid, kind="plan")
    assert plan["page"]["total"] == len(plan["clusters"]) > 0 and plan["counts"]["staged"] == 1
    cl = c.ok(
        "get_assembly",
        session=sid,
        kind="cluster",
        cluster=next(r["id"] for r in plan["clusters"] if r["own"]),
    )
    assert cl["members"]
    assert c.ok("get_assembly", session=sid, kind="proposal")["draft_hash"].startswith("sha256:")


def test_21_ops_are_refused_and_reviewed_is_not_in_the_schema(ctx: Ctx) -> None:
    ops = [{"op": "params", "params": {"seed": 3}}] * 21
    ctx.c.err("propose_assembly", "invalid_arguments", session=ctx.sid, ops=ops)
    op = schemas.BY_NAME["propose_assembly"].input["properties"]["ops"]["items"]
    assert "review" in op["properties"]["op"]["enum"]
    assert op["properties"]["state"] == {"const": "skipped"}


def test_a_second_mcp_session_runs_the_plan_to_the_end(ctx: Ctx) -> None:
    ctx.c.ok("propose_assembly", session=ctx.sid, start="proposal", ops=[FAST_PARAMS])
    second = McpClient(ctx.server.port, ctx.token)
    second.initialize()
    card = second.ok("get_assembly", session=ctx.sid, kind="card")
    assert card["step_id"].startswith("st:")
    out: dict[str, Any] = second.ok("assembly_step", session=ctx.sid, answer="auto", max_steps=500, wait_s=10)
    for _ in range(60):
        if out["result"] != "running":
            break
        job = second.ok("get_job", session=ctx.sid, job=out["job"])
        if job["status"] != "running":
            break
        import time

        time.sleep(2)
    done = second.ok("get_assembly", session=ctx.sid, kind="summary")
    assert done["current"] is None and done["counts"]["todo"] == 0


def test_run_placer_scope_input_is_checked(ctx: Ctx) -> None:
    ctx.c.err("run_placer", "invalid_arguments", session=ctx.sid, mode="improve", scope={"refs": []})
    ctx.c.err("run_placer", "no_plan", session=ctx.sid, mode="improve", scope={"cluster": "cl-1"})
