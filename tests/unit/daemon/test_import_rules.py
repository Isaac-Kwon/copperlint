"""The daemon and MCP packages use the standard library for HTTP and MCP, no third-party servers."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src" / "copperlint"
BANNED = {
    "requests", "httpx", "aiohttp", "flask", "fastapi", "starlette", "uvicorn", "tornado", "websockets",
    "mcp", "anyio", "pydantic", "sse_starlette", "werkzeug", "bottle", "cherrypy", "gunicorn",
}  # fmt: skip


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_no_third_party_http_or_mcp_packages() -> None:
    for pkg in ("daemon", "mcp"):
        for f in (SRC / pkg).rglob("*.py"):
            assert not (_imports(f) & BANNED), f


def test_daemon_does_not_write_into_pure_packages() -> None:
    for pkg in ("core", "rules", "intent", "solver"):
        for f in (SRC / pkg).rglob("*.py"):
            text = f.read_text(encoding="utf-8")
            assert "copperlint.daemon" not in text, f
