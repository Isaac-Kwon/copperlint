"""The ``copperlint mcp-stdio`` shim: newline-delimited JSON-RPC on stdin/stdout, forwarded to the daemon.

An agent configures ``copperlint mcp-stdio`` once; the shim finds (or starts) the daemon through
``daemon.json``, adds the bearer token and the MCP session headers, and survives daemon restarts by
replaying the client's ``initialize``. Logs go to stderr only; the token is never printed.

``--profile NAME`` asks for one stage's tool set (``/mcp?profile=NAME``). A reply the daemon sends as a short
event stream (a ``notifications/tools/list_changed`` before the answer, in the ``dynamic`` stage setting) is
written out as one line per message.
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import urllib.parse
from collections.abc import Callable
from typing import Any, TextIO

from copperlint.daemon.runtime import DaemonInfo, Paths, ensure_daemon

JsonDict = dict[str, Any]
Locate = Callable[[bool], DaemonInfo]
"""``locate(refresh)``: the current daemon; ``refresh`` re-reads ``daemon.json`` (may start the daemon)."""

SESSION_HEADER = "Mcp-Session-Id"
VERSION_HEADER = "MCP-Protocol-Version"
REINIT_ID = "copperlint-reinit"


def _rpc_error(req_id: Any, code: int, message: str) -> str:
    return json.dumps(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}},
        sort_keys=True,
        separators=(",", ":"),
    )


class StdioShim:
    def __init__(
        self,
        locate: Locate,
        stdin: TextIO,
        stdout: TextIO,
        stderr: TextIO,
        *,
        timeout_s: float = 120.0,
        profile: str | None = None,
    ) -> None:
        self._locate = locate
        self._in = stdin
        self._out = stdout
        self._err = stderr
        self._timeout = timeout_s
        self._write_lock = threading.Lock()
        self._info: DaemonInfo | None = None
        self._session_id: str | None = None
        self._version: str | None = None
        self._init_msg: JsonDict | None = None
        self._path = "/mcp" + (f"?profile={urllib.parse.quote(profile)}" if profile else "")

    # ---- output
    def _emit(self, text: str) -> None:
        with self._write_lock:
            self._out.write(text + "\n")
            self._out.flush()

    def _log(self, text: str) -> None:
        print(f"copperlint mcp-stdio: {text}", file=self._err, flush=True)

    # ---- transport
    def _post(self, method: str, body: bytes | None, with_session: bool) -> tuple[int, dict[str, str], bytes]:
        info = self._info
        assert info is not None
        conn = http.client.HTTPConnection("127.0.0.1", info.port, timeout=self._timeout)
        try:
            headers = {
                "Authorization": f"Bearer {info.token}",
                "Accept": "application/json, text/event-stream",
            }
            if body is not None:
                headers["Content-Type"] = "application/json"
            if with_session and self._session_id:
                headers[SESSION_HEADER] = self._session_id
                if self._version:
                    headers[VERSION_HEADER] = self._version
            conn.request(method, self._path, body=body, headers=headers)
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def _connect(self, refresh: bool) -> None:
        self._info = self._locate(refresh)

    def _capture(self, msg: JsonDict, headers: dict[str, str], body: bytes) -> None:
        if msg.get("method") != "initialize":
            return
        sid = headers.get(SESSION_HEADER.lower())
        if sid:
            self._session_id = sid
        try:
            version = json.loads(body)["result"]["protocolVersion"]
        except (ValueError, KeyError, TypeError):
            return
        if isinstance(version, str):
            self._version = version

    def _reinitialise(self) -> None:
        """New daemon or expired session: replay the client's initialize so later calls work."""
        self._session_id = None
        self._version = None
        if self._init_msg is None:
            return
        init = dict(self._init_msg)
        init["id"] = REINIT_ID
        status, headers, body = self._post("POST", json.dumps(init).encode("utf-8"), False)
        if status != 200:
            raise OSError(f"re-initialize failed with HTTP {status}")
        self._capture(init, headers, body)
        note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8")
        self._post("POST", note, True)

    def _send(self, raw: bytes, msg: JsonDict) -> tuple[int, dict[str, str], bytes]:
        is_init = msg.get("method") == "initialize"
        for attempt in (0, 1):
            try:
                if self._info is None:
                    self._connect(False)
                status, headers, body = self._post("POST", raw, not is_init)
                lost = status == 401 or (status == 404 and not is_init and self._session_id is not None)
                if not lost:
                    self._capture(msg, headers, body)
                    return status, headers, body
            except (OSError, http.client.HTTPException) as exc:
                if attempt:
                    raise
                self._log(f"daemon not reachable ({type(exc).__name__}); reconnecting")
            if attempt:
                return status, headers, body  # pyright: ignore[reportPossiblyUnbound]
            self._connect(True)
            if not is_init:
                self._reinitialise()
        raise OSError("unreachable")  # pragma: no cover

    # ---- one client message
    def handle(self, line: str) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            self._emit(_rpc_error(None, -32700, "parse error"))
            return
        if not isinstance(msg, dict):
            self._emit(_rpc_error(None, -32600, "a single JSON-RPC message per line is expected"))
            return
        m: JsonDict = msg  # pyright: ignore[reportUnknownVariableType]
        if m.get("method") == "initialize":
            self._init_msg = m
        req_id = m.get("id")
        is_request = "method" in m and "id" in m
        try:
            status, headers, body = self._send(line.encode("utf-8"), m)
        except (OSError, http.client.HTTPException) as exc:
            self._log(f"daemon call failed: {type(exc).__name__}: {exc}")
            if is_request:
                self._emit(_rpc_error(req_id, -32603, "the copperlint daemon is not reachable"))
            return
        if status in (202, 204) or not body:
            return
        if headers.get("content-type", "").startswith("text/event-stream"):
            messages = sse_messages(body.decode("utf-8", "replace"))
            for extra in messages[:-1]:  # notifications before the answer
                self._emit(extra)
            if not messages:
                if is_request:
                    self._emit(_rpc_error(req_id, -32603, "the daemon sent an empty event stream"))
                return
            body = messages[-1].encode("utf-8")
        text = body.decode("utf-8", "replace")
        try:
            doc = json.loads(text)
        except ValueError:
            doc = None
        if isinstance(doc, dict) and doc.get("jsonrpc") == "2.0":  # pyright: ignore[reportUnknownMemberType]
            self._emit(text)
        elif is_request:
            code = ""
            if isinstance(doc, dict):
                err = doc.get("error")  # pyright: ignore[reportUnknownMemberType,reportUnknownVariableType]
                code = str(err.get("code", "")) if isinstance(err, dict) else ""  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
            self._emit(_rpc_error(req_id, -32603, f"daemon answered HTTP {status} {code}".strip()))

    def run(self) -> int:
        for line in self._in:
            line = line.strip()
            if line:
                self.handle(line)
        self._close_session()
        return 0

    def _close_session(self) -> None:
        if self._info is None or not self._session_id:
            return
        try:
            self._post("DELETE", None, True)
        except (OSError, http.client.HTTPException):
            pass


def sse_messages(text: str) -> list[str]:
    """The ``data`` of each event of a finished event stream (one JSON-RPC message each), in order."""
    out: list[str] = []
    data: list[str] = []
    for line in text.splitlines():
        if not line:
            if data:
                out.append("\n".join(data))
                data = []
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    if data:
        out.append("\n".join(data))
    return out


def main(*, start: bool = True, profile: str | None = None) -> int:
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    paths = Paths.from_env()

    def locate(refresh: bool) -> DaemonInfo:
        return ensure_daemon(paths, start=start)

    try:
        info = locate(False)
    except RuntimeError as exc:
        print(f"copperlint mcp-stdio: {exc}", file=sys.stderr)
        return 2
    shim = StdioShim(locate, sys.stdin, sys.stdout, sys.stderr, profile=profile)
    shim._info = info  # noqa: SLF001 - the first lookup is reused
    return shim.run()
