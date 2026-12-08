"""Replays the planner session of this folder's README against a committed board, in process.

It starts a private daemon on a temporary folder, registers the example note as a datasheet, and calls the
same MCP tools an agent would. The raw calls and answers go to the folder given as the first argument.
The board is read, never written; the intent file lands next to a temporary copy of the board.

    uv run python examples/planner/replay.py OUT_DIR
"""

from __future__ import annotations

import http.client
import json
import secrets
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from copperlint.daemon import planner
from copperlint.daemon.board import create_session
from copperlint.daemon.runtime import Config, Paths
from copperlint.daemon.server import DaemonServer
from copperlint.daemon.service import Daemon
from copperlint.io.documents import DocStore

HERE = Path(__file__).resolve().parent
BOARD = HERE.parents[1] / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"
NOTE = HERE / "ldl1117-layout-note.html"
QUOTE = "Place the output capacitor within 2 mm of the OUT pin"


class Client:
    def __init__(self, port: int, token: str) -> None:
        self.port, self.token, self.sid, self.next_id = port, token, None, 1
        self.log: list[dict[str, Any]] = []

    def _post(self, msg: dict[str, Any]) -> tuple[Any, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.sid:
            headers["Mcp-Session-Id"] = self.sid
        conn.request("POST", "/mcp", json.dumps(msg), headers)
        r = conn.getresponse()
        body = r.read()
        return (json.loads(body) if body else None), {k.lower(): v for k, v in r.getheaders()}

    def start(self) -> None:
        init = {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"},
        }
        _, headers = self._post(init)
        self.sid = headers["mcp-session-id"]
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, name: str, **arguments: Any) -> dict[str, Any]:
        msg = {
            "jsonrpc": "2.0",
            "id": self.next_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        self.next_id += 1
        doc, _ = self._post(msg)
        out = json.loads(doc["result"]["content"][0]["text"])
        self.log.append(
            {"call": name, "arguments": arguments, "error": doc["result"]["isError"], "result": out}
        )
        return out


def approve_and_lint(board: Path, intent: Path, data_dir: Path, out_dir: Path) -> dict[str, Any]:
    """The person's step: lint, approve with the CLI, lint again. Only approved entries change a result."""
    import contextlib
    import io
    import os

    from copperlint.cli import main as cli

    def run(*args: str) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli(list(args))
        return f"exit {code}\n{buf.getvalue()}"

    def lint(name: str) -> dict[str, Any]:
        report = out_dir / f"{name}.json"
        run("lint", str(board), "--intent", str(intent), "-o", str(report))
        body = json.loads(report.read_text(encoding="utf-8"))["body"]
        report.unlink()
        return {
            "prox_decap": body["summary"]["by_rule"].get("PROX-DECAP"),
            "overrides": body["summary"]["overrides"],
            "hard": body["summary"]["hard"],
        }

    previous = os.environ.get("COPPERLINT_DATA_DIR")
    os.environ["COPPERLINT_DATA_DIR"] = str(data_dir)  # where `documents add` stored the note
    try:
        result: dict[str, Any] = {"lint_before": lint("before")}
        result["approve"] = run(
            "intent", "approve", "--intent", str(intent), "--board", str(board), "--by", "Your Name",
            "limits/U4_OUT_DECAP", "groups/LDO_5V",
        )  # fmt: skip
        result["lint_after"] = lint("after")
    finally:
        if previous is None:
            os.environ.pop("COPPERLINT_DATA_DIR", None)
        else:
            os.environ["COPPERLINT_DATA_DIR"] = previous
    return result


def main(argv: list[str]) -> int:
    out_dir = Path(argv[1]) if len(argv) > 1 else Path(tempfile.mkdtemp())
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp())
    board = work / "board" / BOARD.name
    board.parent.mkdir()
    board.write_bytes(BOARD.read_bytes())
    planner.NOW = lambda: datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC)  # a fixed stamp, so reruns match
    paths = Paths(work / "run", work / "data", work / "config.toml")
    daemon = Daemon(paths, Config(), instance_id=secrets.token_hex(4), session_factory=create_session)
    token = secrets.token_urlsafe(32)
    server = DaemonServer(daemon, token)
    thread = server.start_in_thread()
    try:
        c = Client(server.port, token)
        c.start()
        sid = c.call("open_session", mode="offline", board_path=str(board))["session"]
        c.call("get_planner_context", session=sid, kind="parts")
        # What a person does between the two reads: copperlint documents add FILE --mpn PART
        doc = DocStore(paths.data_dir / "documents").register_file(NOTE, mpn="LDL1117S50").doc
        c.call("get_planner_context", session=sid, kind="parts")
        c.call("get_planner_context", session=sid, kind="document", doc=doc, find="output capacitor")
        c.call("get_planner_context", session=sid, kind="suggestions")
        c.call("get_planner_context", session=sid, kind="kinds", refs=["PROX-DECAP", "CON-DIST"])
        entries: list[dict[str, Any]] = [
            {
                "section": "groups",
                "entry": {
                    "id": "LDO_5V",
                    "components": ["U4", "C8", "C9"],
                    "lead": "U4",
                    "provenance": {"evidence": "the regulator and its two capacitors belong together"},
                },
            },
            {
                "section": "limits",
                "entry": {
                    "id": "U4_OUT_DECAP",
                    "rule": "PROX-DECAP",
                    "param": "max_distance_mm",
                    "value": 2.0,
                    "on": {"pin": "U4.2"},
                    "citations": [{"doc": doc, "page": 1, "quote": QUOTE}],
                },
            },
        ]
        accept = ["anchors/ANCHOR_J1", "anchors/ANCHOR_J4", "anchors/ANCHOR_J5"]
        c.call("propose_intent", session=sid, entries=entries, accept=accept, dry_run=True)
        c.call("propose_intent", session=sid, entries=entries, accept=accept)
        c.call("get_planner_context", session=sid, kind="verify")
        intent = board.parent / "copperlint" / "design_intent.yaml"
        (out_dir / "design_intent.yaml").write_bytes(intent.read_bytes())
        approval = approve_and_lint(board, intent, paths.data_dir, out_dir)
        (out_dir / "approval.json").write_text(
            json.dumps(approval, indent=1, sort_keys=True), encoding="utf-8"
        )
        (out_dir / "calls.json").write_text(json.dumps(c.log, indent=1, sort_keys=True), encoding="utf-8")
        (out_dir / "doc_id.txt").write_text(doc, encoding="utf-8")
        print(f"wrote {out_dir}")
    finally:
        daemon.request_shutdown()
        thread.join(15)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
