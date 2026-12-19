"""One lock per board session for the writers of its intent file that read, decide and write in steps
(a correction answer, its undo, an agent's proposal): they never interleave on one board, and a stalled
board never holds up another."""

from __future__ import annotations

import threading

_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.Lock()


def answer_lock(sid: str) -> threading.Lock:
    with _GUARD:
        return _LOCKS.setdefault(sid, threading.Lock())
