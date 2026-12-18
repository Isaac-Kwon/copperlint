"""A small HTTP server for a decision model on your own GPU machine, so copperlint's assembler can use it
as the chat service "Other decision model server".

It wraps Perplexity's ``pplx_decider`` package (shipped in the model repository on Hugging Face) and speaks
the shape copperlint sends: ``POST /decisions`` (also ``/v1/decisions``) with ``{"model", "state",
"questions"}``, answered with ``{"answers": {...}, "usage": {...}, "model": ...}``; ``GET /models`` (also
``/v1/models``) lists the one model; ``GET /health`` says whether it is loaded.

It runs on the GPU machine, not inside copperlint: Python 3.12+, torch with CUDA, and the model's
``requirements.txt``. It imports nothing from copperlint and writes no files. Board data that reaches it
stays on that machine; nothing is logged but the request line, its size and the time it took.

Usage on the GPU machine::

    python decider_server.py --checkpoint perplexity-ai/pplx-decider-v1.3 --host 100.x.y.z --port 8765

``--host`` is the address to listen on: 127.0.0.1 (default, this machine only), the machine's Tailscale
address (reachable from your tailnet only), or 0.0.0.0 (every network: give ``--key-env`` then). With
``--key-env NAME`` every request must carry ``Authorization: Bearer <value of NAME>``.

Exit codes: 0 stopped, 2 usage error or the model could not be loaded.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

JsonDict = dict[str, Any]
Decide = Callable[[JsonDict], JsonDict]
"""``request -> response``: raises ``ValueError`` for a request the model refuses (``RequestError``) and
``OverflowError`` for one that is too long (``LengthError``)."""

MAX_BODY = 8 * 1024 * 1024
"""Largest request body accepted, in bytes (a copperlint step is about 2 kB)."""
DEFAULT_PORT = 8765
DEFAULT_CHECKPOINT = "perplexity-ai/pplx-decider-v1.3"
DECIDE_PATHS = ("/decisions", "/v1/decisions")
MODEL_PATHS = ("/models", "/v1/models")
ALLOWED_FIELDS = ("model", "state", "questions")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self, address: tuple[str, int], decide: Decide, model: str, key: str = "", quiet: bool = False
    ) -> None:
        super().__init__(address, Handler)
        self.decide = decide
        self.model = model
        self.key = key
        self.quiet = quiet
        self.served = 0
        self.lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server: Server  # pyright: ignore[reportIncompatibleVariableOverride]
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's name
        if not self.server.quiet:
            sys.stderr.write(f"{self.address_string()} {format % args}\n")

    def _send(self, status: int, doc: Mapping[str, Any]) -> None:
        raw = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _error(self, status: int, message: str) -> None:
        self._send(status, {"error": {"code": status, "message": message}})

    def _authorised(self) -> bool:
        key = self.server.key
        if not key:
            return True
        given = self.headers.get("Authorization", "")
        if given.startswith("Bearer ") and hmac.compare_digest(
            given[len("Bearer ") :].encode(), key.encode()
        ):
            return True
        self._error(401, "missing or wrong API key")
        return False

    def _path(self) -> str:
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def do_GET(self) -> None:
        path = self._path()
        if path == "/health":
            self._send(200, {"status": "ok", "model": self.server.model, "served": self.server.served})
        elif path in MODEL_PATHS:
            if self._authorised():
                row = {"id": self.server.model, "object": "model", "supported_endpoints": ["/v1/decisions"]}
                self._send(200, {"object": "list", "data": [row]})
        else:
            self._error(404, f"no route {path}")

    def do_POST(self) -> None:
        path = self._path()
        try:
            size = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            size = -1
        # Read the body before any reply: a reply sent while body bytes are still unread makes the
        # server close the socket with data pending, and the client then sees a reset instead of the reply.
        if size > MAX_BODY:
            self.close_connection = True
            raw = b""
        else:
            raw = self.rfile.read(size) if size >= 0 else b""
        if path not in DECIDE_PATHS:
            self._error(404, f"no route {path}")
            return
        if not self._authorised():
            return
        if size < 0:
            self._error(411, "Content-Length is required")
            return
        if size > MAX_BODY:
            self._error(413, f"the request is larger than {MAX_BODY} bytes")
            return
        try:
            doc = json.loads(raw)
        except ValueError:
            self._error(400, "the body is not JSON")
            return
        request, problem = parse_request(doc, self.server.model)
        if request is None:
            self._error(400, problem)
            return
        t0 = time.perf_counter()
        try:
            response = self.server.decide(request)
        except OverflowError as exc:
            self._error(413, str(exc))
            return
        except ValueError as exc:
            self._error(400, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - one bad request must not stop the server
            sys.stderr.write(f"decide failed: {type(exc).__name__}: {exc}\n")
            self._error(500, f"the model failed: {type(exc).__name__}")
            return
        with self.server.lock:
            self.server.served += 1
        if not self.server.quiet:
            ms = round((time.perf_counter() - t0) * 1000)
            sys.stderr.write(f"decided {len(request['questions'])} question(s), {size} bytes, {ms} ms\n")
        self._send(200, {**response, "model": self.server.model})


def parse_request(doc: Any, model: str) -> tuple[JsonDict | None, str]:
    """``(request for decide, "")`` or ``(None, why)``: ``state`` and ``questions`` only; ``model``, when
    given, must name the served model."""
    if not isinstance(doc, dict):
        return None, "the body must be a JSON object"
    body: JsonDict = dict(doc)  # pyright: ignore[reportUnknownArgumentType]
    extra = sorted(k for k in body if k not in ALLOWED_FIELDS)
    if extra:
        return None, f"unknown fields {', '.join(extra)}; this server takes model, state and questions"
    asked = body.get("model")
    if asked not in (None, "", model):
        return None, f"this server serves {model!r}, not {asked!r}"
    if "state" not in body:
        return None, "state is required"
    questions = body.get("questions")
    if not isinstance(questions, dict) or not questions:
        return None, "questions must be a non-empty object of question id: question"
    return {"state": body["state"], "questions": questions}, ""


def load_decider(checkpoint: str, *, fast: bool, mode: str, max_length: int | None) -> Decide:
    """The model's ``decide``, with its error types mapped to ``ValueError`` / ``OverflowError``."""
    from huggingface_hub import snapshot_download  # pyright: ignore[reportMissingImports]

    path = Path(checkpoint)
    root = path if path.is_dir() else Path(snapshot_download(checkpoint))
    sys.path.insert(0, str(root / "source" / "src"))
    import pplx_decider  # pyright: ignore[reportMissingImports]

    kwargs: JsonDict = {"device": "cuda", "fast": fast, "mode": mode}
    if max_length is not None:
        kwargs["max_length"] = max_length
    decider = pplx_decider.Decider.from_pretrained(root, **kwargs)  # pyright: ignore
    if fast:
        decider.warmup()  # pyright: ignore

    def decide(request: JsonDict) -> JsonDict:
        try:
            return decider.decide(request)  # pyright: ignore
        except pplx_decider.LengthError as exc:  # pyright: ignore
            raise OverflowError(str(exc)) from None  # pyright: ignore
        except pplx_decider.RequestError as exc:  # pyright: ignore
            raise ValueError(str(exc)) from None  # pyright: ignore

    return decide


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="decider_server", description=__doc__.split("\n\n")[0] if __doc__ else ""
    )
    p.add_argument(
        "--checkpoint", default=DEFAULT_CHECKPOINT, help="Hugging Face repo id or a downloaded folder"
    )
    p.add_argument("--model-name", default=None, help="the id clients send and see (default: the repo id)")
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (default this machine only)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--key-env", default=None, metavar="NAME", help="require Authorization: Bearer $NAME")
    p.add_argument("--fast", action="store_true", help="the fast path (needs requirements-fast.txt)")
    p.add_argument("--mode", choices=("separate", "isolated"), default="separate")
    p.add_argument("--max-length", type=int, default=None, help="tokens per sequence (model default 32768)")
    p.add_argument("--quiet", action="store_true", help="log nothing per request")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    key = ""
    if args.key_env:
        key = os.environ.get(args.key_env, "")
        if not key:
            print(f"decider_server: environment variable {args.key_env} is not set", file=sys.stderr)
            return 2
    elif args.host not in ("127.0.0.1", "localhost", "::1") and not args.host.startswith("100."):
        print(
            f"decider_server: listening on {args.host} with no key; anyone who reaches this port can use the "
            "model (give --key-env to require one)",
            file=sys.stderr,
        )
    name = args.model_name or (
        args.checkpoint if not Path(args.checkpoint).is_dir() else Path(args.checkpoint).name
    )
    print(f"decider_server: loading {args.checkpoint} ...", file=sys.stderr)
    try:
        decide = load_decider(args.checkpoint, fast=args.fast, mode=args.mode, max_length=args.max_length)
    except Exception as exc:  # noqa: BLE001 - say why and stop
        print(f"decider_server: the model could not be loaded: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    server = Server((args.host, args.port), decide, name, key, args.quiet)
    print(f"decider_server: {name} at http://{args.host}:{args.port}/decisions", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
