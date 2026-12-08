"""Polling schedule and change debouncing for a board session's watcher (runs inside the board worker).

KiCad's IPC API has no events, so the worker polls footprint poses between commands. A change is acted on
once it has stayed the same for ``delay`` seconds, or ``max_wait`` after a change was first seen (a user
dragging for a long time), so a burst of edits produces one lint. Times come from an injected monotonic clock.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Debouncer:
    """Feed it every polled state hash; ``observe`` returns the hash to act on, or None to wait."""

    delay: float = 0.3
    max_wait: float = 2.0
    _known: str | None = None
    _pending: str | None = None
    _first: float = 0.0
    _changed: float = 0.0

    @property
    def known(self) -> str | None:
        return self._known

    @property
    def pending(self) -> bool:
        return self._pending is not None

    def reset(self, known: str) -> None:
        """The state copperlint itself produced (after its own step) or adopted."""
        self._known = known
        self._pending = None

    def observe(self, h: str, now: float) -> str | None:
        if self._known is None:
            self._known = h
            return None
        if h == self._known and self._pending is None:
            return None
        if self._pending is None:
            self._pending, self._first, self._changed = h, now, now
            return None
        if h != self._pending:
            self._pending, self._changed = h, now
        if now - self._changed >= self.delay or now - self._first >= self.max_wait:
            self._pending = None
            if h == self._known:
                return None  # changed and changed back
            self._known = h
            return h
        return None

    def next_poll(self, base_interval: float) -> float:
        """Seconds until the next poll: soon while a change settles."""
        return min(self.delay, base_interval) if self._pending is not None else base_interval


Boxes = dict[str, tuple[int, int, int, int]]


@dataclass
class BoxWatch:
    """First-stage change signal: KiCad's bounding boxes of the known footprints, keyed by uuid.

    A box read costs milliseconds where a full ``get_footprints`` costs seconds on a big board, so the
    worker polls boxes and reads the full poses only when the boxes changed (or while a change settles).

    Blind spots, covered by ``full_every``, a slower periodic full read: a 180 degree rotation of a
    point-symmetric part leaves its box unchanged; a flip of a symmetric part likewise; lock and attribute
    changes never touch a box; a part added to the board is not in the uuid list that is asked for (a
    deleted one shortens the answer, so that is seen). The order of the answer is never used.
    """

    full_every: float
    _baseline: tuple[tuple[str, tuple[int, int, int, int]], ...] | None = None
    _last_full: float = 0.0

    @staticmethod
    def _sig(boxes: Boxes) -> tuple[tuple[str, tuple[int, int, int, int]], ...]:
        return tuple(sorted(boxes.items()))

    def full_needed(self, boxes: Boxes, now: float) -> bool:
        """True when the full poses are due: nothing known yet, boxes changed, or the slow read is due."""
        if self._baseline is None or self._sig(boxes) != self._baseline:
            return True
        return now - self._last_full >= self.full_every

    def full_done(self, boxes: Boxes | None, now: float) -> None:
        """Record a full read; ``boxes`` were read just before it (``None``: no box signal available)."""
        self._baseline = self._sig(boxes) if boxes is not None else None
        self._last_full = now


@dataclass
class Backoff:
    """Grows from ``start`` by ``factor`` up to ``cap``; ``reset`` to start again."""

    start: float
    factor: float
    cap: float
    current: float = 0.0

    def __post_init__(self) -> None:
        self.current = self.start

    def next(self) -> float:
        value = self.current
        self.current = min(self.current * self.factor, self.cap)
        return value

    def reset(self) -> None:
        self.current = self.start


def placement_interval(last_read_s: float, lo: float, hi: float) -> float:
    """Poll interval for placements: four times the last read time, clamped to [lo, hi]."""
    return max(lo, min(hi, 4.0 * last_read_s))
