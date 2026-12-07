"""Result size budget, page fitting and cursors for the MCP tools.

Every tool result text (compact sorted JSON) stays within ``BUDGET`` characters. Paged tools build their
output for a candidate number of rows and keep the largest count that fits (at least one row).
"""

from __future__ import annotations

import base64
import binascii
import json
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Generic, TypeVar

from copperlint.daemon.errors import ServiceError
from copperlint.rules.report import DEFAULT_PAGE_CHARS

T = TypeVar("T")
V = TypeVar("V")
BUDGET = DEFAULT_PAGE_CHARS
"""Characters of one tool result text."""
CURSOR_VERSION = 1


def dumps(obj: Any) -> str:
    """The text of a tool result: compact, sorted keys, non-ASCII kept."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def size(obj: Any) -> int:
    return len(dumps(obj))


def fit_rows(
    build: Callable[[Sequence[T]], dict[str, Any]], rows: Sequence[T], limit: int, budget: int = BUDGET
) -> tuple[int, dict[str, Any], bool]:
    """The largest ``n <= limit`` rows whose built output fits ``budget``; at least one row when any remain.

    Returns ``(n, output, fits)``; ``fits`` is False when even one row (or none) is over budget.
    """
    cap = min(limit, len(rows))
    if cap == 0:
        out = build([])
        return 0, out, size(out) <= budget
    lo, hi = 1, cap
    best = 0
    while lo <= hi:  # output size grows with the row count
        mid = (lo + hi) // 2
        if size(build(rows[:mid])) <= budget:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    if best == 0:
        out = build(rows[:1])
        return 1, out, False
    return best, build(rows[:best]), True


# ---- cursors ---------------------------------------------------------------------------------------


def filter_hash(filters: Mapping[str, Any]) -> str:
    import hashlib

    return hashlib.sha256(dumps(filters).encode("utf-8")).hexdigest()[:8]


def encode_cursor(tool: str, state_hash: str, filters_hash: str, offset: int, session: str) -> str:
    doc = {
        "v": CURSOR_VERSION,
        "k": tool,
        "s": state_prefix(state_hash),
        "f": filters_hash,
        "o": offset,
        "b": session,
    }
    return base64.urlsafe_b64encode(dumps(doc).encode("utf-8")).decode("ascii").rstrip("=")


def state_prefix(state_hash: str) -> str:
    """First 16 hex characters of a ``sha256:<hex>`` hash."""
    return state_hash.removeprefix("sha256:")[:16]


def decode_cursor(cursor: str, tool: str, session: str) -> dict[str, Any]:
    """The cursor fields, or ``cursor_invalid`` when malformed or issued by another tool or session."""
    bad = ServiceError("cursor_invalid", "cursor is not valid; fetch the first page again")
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        doc = json.loads(raw.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise bad from None
    if not isinstance(doc, dict):
        raise bad
    d: dict[str, Any] = doc  # pyright: ignore[reportUnknownVariableType]
    if (
        d.get("v") != CURSOR_VERSION
        or d.get("k") != tool
        or d.get("b") != session
        or not isinstance(d.get("s"), str)
        or not isinstance(d.get("f"), str)
        or not isinstance(d.get("o"), int)
        or isinstance(d.get("o"), bool)
        or d["o"] < 0
    ):
        raise bad
    return d


class LruMap(Generic[V]):
    """A small thread-safe LRU map."""

    def __init__(self, capacity: int) -> None:
        self._cap = capacity
        self._items: OrderedDict[str, V] = OrderedDict()
        self._lock = threading.Lock()

    def put(self, key: str, value: V) -> None:
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self._cap:
                self._items.popitem(last=False)

    def get(self, key: str) -> V | None:
        with self._lock:
            v = self._items.get(key)
            if v is not None:
                self._items.move_to_end(key)
            return v
