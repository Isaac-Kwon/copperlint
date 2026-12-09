"""Measure a scripted agent session against a private copperlint daemon over the MCP HTTP transport.

The script is a JSON list of ``{"tool": ..., "args": {...}}`` steps. The string ``"$state_hash"`` in an
argument is replaced by the latest live state hash the server returned. Per call the runner records result
characters (a token proxy), server wall time and the score key; the totals go to stdout as JSON.

    py bench/agent_loop/run_session.py --board work/board.kicad_pcb \
        --script bench/agent_loop/example_script.json

The board must be a scratch copy (a path under ``fixtures/`` is refused). The daemon runs with its own run and
data folders and is stopped at the end. Standard library only.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

Json = dict[str, Any]


def _cli(*args: str, env: dict[str, str]) -> str:
    out = subprocess.run(
        [sys.executable, "-m", "copperlint", *args], env=env, capture_output=True, text=True, check=True
    )
    return out.stdout


def _open_offline(port: int, token: str, board: Path) -> None:
    """Open the board as an offline session (no window: the measured session is the agent's)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
    body = json.dumps({"mode": "offline", "board_path": str(board)})
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    conn.request("POST", "/api/v1/sessions", body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    if resp.status != 200:
        raise SystemExit(f"the daemon refused the board: HTTP {resp.status} {raw[:300]!r}")


class Client:
    def __init__(self, port: int, token: str) -> None:
        self.port, self.token = port, token
        self.sid = ""
        self.ver = ""

    def post(self, body: Json) -> tuple[dict[str, str], Json]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=300)
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if self.sid:
            headers["Mcp-Session-Id"] = self.sid
            headers["MCP-Protocol-Version"] = self.ver
        conn.request("POST", "/mcp", body=json.dumps(body), headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return {k.lower(): v for k, v in resp.getheaders()}, json.loads(raw) if raw else {}

    def initialize(self) -> str:
        init = {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "bench", "version": "0"},
        }
        headers, doc = self.post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init})
        self.sid = headers["mcp-session-id"]
        self.ver = doc["result"]["protocolVersion"]
        self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return str(doc["result"].get("instructions", ""))

    def call(self, tool: str, args: Json) -> tuple[str, bool]:
        _, doc = self.post(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": args}}
        )
        if "error" in doc:
            return json.dumps(doc["error"]), True
        res = doc["result"]
        return "".join(c.get("text", "") for c in res["content"]), bool(res.get("isError"))


def _summary_score(doc: Json) -> Json | None:
    summary = doc.get("summary")
    if isinstance(summary, dict) and "hard" in summary:
        return {"hard": summary["hard"], "soft_cost": summary.get("soft_cost")}  # pyright: ignore[reportUnknownVariableType]
    return None


def _is_preview(step: Json) -> bool:
    """A preview: apply_actions with dry_run (or the old preview_actions name, still accepted)."""
    return step["tool"] == "preview_actions" or (
        step["tool"] == "apply_actions" and step.get("args", {}).get("dry_run") is True
    )


def _subst(value: Any, state_hash: str) -> Any:
    if value == "$state_hash":
        return state_hash
    if isinstance(value, dict):
        return {k: _subst(v, state_hash) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, list):
        return [_subst(v, state_hash) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def run(board: Path, steps: list[Json]) -> Json:
    if "fixtures" in board.resolve().parts:
        raise SystemExit("refusing a board under fixtures/: work on a copy")
    with tempfile.TemporaryDirectory(prefix="copperlint-agent-loop-", ignore_cleanup_errors=True) as tmp:
        env = dict(os.environ, COPPERLINT_RUN_DIR=f"{tmp}/run", COPPERLINT_DATA_DIR=f"{tmp}/data")
        _cli("serve", "--detach", env=env)
        try:
            info = json.loads(Path(tmp, "run", "daemon.json").read_text(encoding="utf-8"))
            _open_offline(info["port"], info["token"], board.resolve())
            client = Client(info["port"], info["token"])
            instructions = client.initialize()
            rows: list[Json] = [{"tool": "initialize", "chars": len(instructions), "seconds": 0.0}]
            state_hash = ""
            for step in steps:
                t0 = time.time()
                text, is_err = client.call(step["tool"], _subst(step.get("args", {}), state_hash))
                row: Json = {
                    "tool": "preview_actions" if _is_preview(step) else step["tool"],
                    "chars": len(text),
                    "seconds": round(time.time() - t0, 3),
                    "error": is_err,
                }
                try:
                    doc = json.loads(text)
                    live = "state_hash_before" if _is_preview(step) else "state_hash_after"
                    state_hash = doc.get(live) or doc.get("state_hash") or state_hash
                    row["score"] = doc.get("score_after") or doc.get("score") or _summary_score(doc)
                except ValueError:
                    pass
                rows.append(row)
        finally:
            _cli("stop", env=env)
    tools = [r["tool"] for r in rows]
    return {
        "calls": len(rows),
        "chars": sum(r["chars"] for r in rows),
        "seconds": round(sum(r["seconds"] for r in rows), 2),
        "previews": tools.count("preview_actions"),
        "applies": tools.count("apply_actions") + tools.count("apply_fix"),
        "errors": sum(1 for r in rows if r.get("error")),
        "steps": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--board", type=Path, required=True)
    ap.add_argument("--script", type=Path, required=True)
    ns = ap.parse_args()
    steps = json.loads(ns.script.read_text(encoding="utf-8"))
    print(json.dumps(run(ns.board, steps), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
