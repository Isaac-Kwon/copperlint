"""A small loopback HTTP client for the CLI, the stdio shim and the plugin scripts. Standard library only."""

from __future__ import annotations

import http.client
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from copperlint.daemon.runtime import DaemonInfo


class DaemonHttpError(Exception):
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        err = body.get("error", {}) if isinstance(body.get("error"), dict) else {}  # pyright: ignore[reportUnknownMemberType]
        super().__init__(f"HTTP {status}: {err.get('code', '?')}: {err.get('message', '')}")
        self.status = status
        self.body = body


def request(
    info: DaemonInfo,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", info.port, timeout=timeout)
    try:
        headers = {"Authorization": f"Bearer {info.token}"}
        data: bytes | None = None
        if body is not None or method == "POST":
            data = json.dumps(body or {}).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            doc = json.loads(raw) if raw else {}
        except ValueError:
            doc = {}
        return resp.status, doc if isinstance(doc, dict) else {}  # pyright: ignore[reportUnknownVariableType]
    finally:
        conn.close()


def call(info: DaemonInfo, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    status, doc = request(info, method, path, body)
    if status >= 400:
        raise DaemonHttpError(status, doc)
    return doc


def health(info: DaemonInfo, timeout: float = 2.0) -> dict[str, Any] | None:
    try:
        status, doc = request(info, "GET", "/api/v1/health", timeout=timeout)
    except (OSError, http.client.HTTPException):
        return None
    return doc if status == 200 else None
