"""Request and response values passed between the HTTP server and the route handlers."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from copperlint.daemon.errors import ServiceError


def dumps(obj: Any) -> bytes:
    """API JSON: sorted keys, UTF-8, compact."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


@dataclass
class Request:
    method: str
    path: str
    """Raw path without the query string, exactly as received."""
    query: dict[str, list[str]]
    headers: Mapping[str, str]
    body: bytes
    auth: str
    """``"none"``, ``"bearer"`` or ``"cookie"``."""
    csrf: str | None = None
    """The CSRF value of a cookie login (None for bearer or anonymous requests)."""
    login_id: str | None = None
    """The id of a cookie login (not a secret; None for bearer or anonymous requests)."""

    def header(self, name: str) -> str | None:
        return self.headers.get(name)

    def q1(self, name: str, default: str | None = None) -> str | None:
        vals = self.query.get(name)
        return vals[-1] if vals else default

    def json(self) -> Any:
        """The body as JSON; an empty body is ``{}``."""
        if not self.body.strip():
            return {}
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ServiceError(
                "invalid_arguments", f"body is not valid JSON: {exc}", http_status=400
            ) from exc

    def json_object(self) -> dict[str, Any]:
        doc = self.json()
        if not isinstance(doc, dict):
            raise ServiceError("invalid_arguments", "body must be a JSON object")
        return doc  # pyright: ignore[reportUnknownVariableType]


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: list[tuple[str, str]] = field(default_factory=lambda: [])
    csp: str | None = None
    """Content-Security-Policy to send (HTML and SVG responses)."""

    @staticmethod
    def json(obj: Any, status: int = 200) -> Response:
        return Response(status, dumps(obj))

    @staticmethod
    def error(err: ServiceError) -> Response:
        return Response(err.http_status, dumps(err.to_dict()), headers=list(err.headers))
