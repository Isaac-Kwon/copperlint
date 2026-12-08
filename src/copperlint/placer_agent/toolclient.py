"""The tool layer the loop talks to: the daemon's MCP endpoint over loopback HTTP (JSON replies).

``ToolClient`` is the only thing the loop needs (``call``), so tests can swap in a fake.
"""

from __future__ import annotations

import http.client
import json
from typing import Any, Protocol

from copperlint.daemon.runtime import DaemonInfo

JsonDict = dict[str, Any]
CALL_TIMEOUT_S = 300.0


class ToolError(Exception):
    def __init__(self, tool: str, code: str, message: str) -> None:
        super().__init__(f"{tool}: {code}: {message}")
        self.tool, self.code, self.message = tool, code, message


class Tools(Protocol):
    def call(self, tool: str, args: JsonDict | None = None) -> JsonDict: ...


class McpHttpClient:
    def __init__(self, info: DaemonInfo, client_name: str = "copperlint-agent-place") -> None:
        self.port, self.token = info.port, info.token
        self._sid = ""
        self._ver = ""
        self._next = 1
        self._initialize(client_name)

    def _post(self, body: JsonDict) -> tuple[dict[str, str], JsonDict]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if self._sid:
            headers["Mcp-Session-Id"] = self._sid
            headers["MCP-Protocol-Version"] = self._ver
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=CALL_TIMEOUT_S)
        try:
            conn.request("POST", "/mcp", body=json.dumps(body), headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            doc = json.loads(raw) if raw else {}
            return {k.lower(): v for k, v in resp.getheaders()}, doc if isinstance(doc, dict) else {}  # pyright: ignore[reportUnknownVariableType]
        finally:
            conn.close()

    def _initialize(self, name: str) -> None:
        init = {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": name, "version": "0"},
        }
        headers, doc = self._post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": init})
        if "result" not in doc or "mcp-session-id" not in headers:
            raise ToolError("initialize", "failed", json.dumps(doc.get("error", doc))[:300])
        self._sid = headers["mcp-session-id"]
        self._ver = doc["result"]["protocolVersion"]
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, tool: str, args: JsonDict | None = None) -> JsonDict:
        self._next += 1
        _, doc = self._post(
            {
                "jsonrpc": "2.0",
                "id": self._next,
                "method": "tools/call",
                "params": {"name": tool, "arguments": args or {}},
            }
        )
        if "error" in doc:
            err = doc["error"]
            raise ToolError(tool, str(err.get("code", "rpc")), str(err.get("message", "")))
        res = doc.get("result", {})
        text = "".join(c.get("text", "") for c in res.get("content", []))
        try:
            out = json.loads(text)
        except ValueError:
            out = {"text": text}
        if not isinstance(out, dict):
            out = {"value": out}
        if res.get("isError"):
            raw_err = out.get("error")
            err: JsonDict = raw_err if isinstance(raw_err, dict) else {}  # pyright: ignore[reportUnknownVariableType]
            raise ToolError(tool, str(err.get("code", "error")), str(err.get("message", text))[:300])
        return out  # pyright: ignore[reportUnknownVariableType]
