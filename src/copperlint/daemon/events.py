"""Event bus with a ring buffer for replay, and the SSE encoding."""

from __future__ import annotations

import datetime as _dt
import json
import queue
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

RING_SIZE = 1000
QUEUE_SIZE = 256
MAX_STREAMS = 8


def utc_now_iso() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class TooManyStreams(Exception):
    pass


class BusClosed(Exception):
    pass


@dataclass(frozen=True)
class Event:
    seq: int | None
    """Daemon-wide sequence number; None for per-stream events (hello, resync) that carry no id."""
    type: str
    data: dict[str, Any]

    def encode(self) -> bytes:
        lines: list[str] = []
        if self.seq is not None:
            lines.append(f"id: {self.seq}")
        lines.append(f"event: {self.type}")
        lines.append(
            "data: " + json.dumps(self.data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        )
        return ("\n".join(lines) + "\n\n").encode("utf-8")


class Subscription:
    def __init__(self, bus: EventBus, session: str | None) -> None:
        self._bus = bus
        self.session = session
        self._q: queue.Queue[Event] = queue.Queue(QUEUE_SIZE)
        self.dropped = False

    def _offer(self, ev: Event) -> bool:
        try:
            self._q.put_nowait(ev)
            return True
        except queue.Full:
            self.dropped = True
            return False

    def get(self, timeout: float) -> Event | None:
        """The next event, or None after ``timeout`` seconds (the caller then sends a ping). A dropped
        stream (queue overflow) raises ``BusClosed``."""
        if self.dropped:
            raise BusClosed
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            if self.dropped:
                raise BusClosed from None
            return None

    def close(self) -> None:
        self._bus._unsubscribe(self)  # pyright: ignore[reportPrivateUsage]


class EventBus:
    def __init__(
        self,
        ring_size: int = RING_SIZE,
        max_streams: int = MAX_STREAMS,
        clock: Callable[[], str] = utc_now_iso,
    ) -> None:
        self._lock = threading.Lock()
        self._ring: deque[Event] = deque(maxlen=ring_size)
        self._seq = 0
        self._subs: list[Subscription] = []
        self._max = max_streams
        self._clock = clock
        self._closed = False

    @property
    def seq(self) -> int:
        return self._seq

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    @staticmethod
    def _wants(sub: Subscription, ev: Event) -> bool:
        if sub.session is None:
            return True
        sess = ev.data.get("session")
        return sess is None or sess == sub.session

    def publish(self, type: str, data: dict[str, Any] | None = None, session: str | None = None) -> int:  # noqa: A002
        payload: dict[str, Any] = dict(data or {})
        payload["session"] = session
        payload["t"] = self._clock()
        with self._lock:
            self._seq += 1
            ev = Event(self._seq, type, payload)
            self._ring.append(ev)
            for sub in list(self._subs):
                if self._wants(sub, ev) and not sub._offer(ev):  # pyright: ignore[reportPrivateUsage]
                    self._subs.remove(sub)
            return self._seq

    def subscribe(self, session: str | None = None, last_event_id: int | None = None) -> Subscription:
        """A new stream. With ``last_event_id`` the events after it are queued first; if they are no longer
        in the ring (or the id is from another run) a ``resync`` event is queued instead."""
        with self._lock:
            if self._closed:
                raise BusClosed
            if len(self._subs) >= self._max:
                raise TooManyStreams
            sub = Subscription(self, session)
            if last_event_id is not None:
                first = self._seq - len(self._ring) + 1
                if last_event_id > self._seq or last_event_id + 1 < first:
                    sub._offer(Event(None, "resync", {"session": None, "t": self._clock()}))  # pyright: ignore[reportPrivateUsage]
                else:
                    for ev in self._ring:
                        if ev.seq is not None and ev.seq > last_event_id and self._wants(sub, ev):
                            sub._offer(ev)  # pyright: ignore[reportPrivateUsage]
            self._subs.append(sub)
            return sub

    def _unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    def close(self) -> None:
        """Send ``bye`` to every stream and refuse new ones."""
        self.publish("bye")
        with self._lock:
            self._closed = True
