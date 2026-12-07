"""MCP tools over the real board session (offline fixture board), not the fake: shapes and the write path."""

from __future__ import annotations

import hashlib
import secrets
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import McpClient

from copperlint.daemon.board import create_session
from copperlint.daemon.runtime import Config, Paths
from copperlint.daemon.server import DaemonServer
from copperlint.daemon.service import Daemon

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"


@pytest.fixture
def mcp(tmp_path: Path) -> Iterator[tuple[McpClient, Path]]:
    board = tmp_path / "boards" / FIXTURE.name
    board.parent.mkdir()
    shutil.copyfile(FIXTURE, board)
    paths = Paths(tmp_path / "run", tmp_path / "data", tmp_path / "config.toml")
    daemon = Daemon(paths, Config(), instance_id=secrets.token_hex(4), session_factory=create_session)
    token = secrets.token_urlsafe(32)
    server = DaemonServer(daemon, token)
    thread = server.start_in_thread()
    client = McpClient(server.port, token)
    client.initialize()
    try:
        yield client, board
    finally:
        daemon.request_shutdown()
        thread.join(15)


def test_offline_agent_loop_through_mcp(mcp: tuple[McpClient, Path]) -> None:
    client, board = mcp
    sha = hashlib.sha256(board.read_bytes()).hexdigest()
    sid = client.ok("open_session", mode="offline", board_path=str(board))["session"]
    summary = client.ok("get_board_summary", session=sid)
    assert summary["mode"] == "offline" and summary["board"]["footprints"] > 0
    assert summary["board"]["outline_bbox_mm"] is not None
    report = client.ok("get_lint_report", session=sid)
    assert "violations" in report
    comps = client.ok("get_components", session=sid)
    ref = comps["components"][0]["ref"]
    action = {"tool": "nudge", "args": {"ref": ref, "dx_mm": 0.2, "dy_mm": 0}}
    pv = client.ok("preview_actions", session=sid, actions=[action])
    assert pv["resolved"][0]["moves"][0]["ref"] == ref
    client.ok("begin", session=sid, label="try")
    out = client.ok(
        "apply_actions", session=sid, actions=[action], expected_state_hash=pv["state_hash_before"]
    )
    assert out["txn"]["state"] == "open"
    done = client.ok("commit", session=sid)
    assert done["txn"]["state"] in ("committed", "rolled_back")
    exported = client.ok("export_copy", session=sid)
    assert Path(exported["path"]).is_file()
    assert hashlib.sha256(board.read_bytes()).hexdigest() == sha
    err = client.err(
        "apply_actions", "flip_unsupported", session=sid, actions=[{"tool": "flip", "args": {"ref": ref}}]
    )
    assert err["code"] == "flip_unsupported"
