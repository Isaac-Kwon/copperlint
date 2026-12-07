"""Event bus and SSE stream (ordering, replay, resync, ping, limits, bye)."""

from __future__ import annotations

import http.client
import threading
import time

import pytest

from copperlint.daemon.events import BusClosed, EventBus, TooManyStreams

from .conftest import Running


def test_bus_orders_and_replays() -> None:
    bus = EventBus(clock=lambda: "T")
    for i in range(5):
        bus.publish("state", {"i": i}, session="s1")
    sub = bus.subscribe(last_event_id=2)
    got = [sub.get(0.1) for _ in range(3)]
    assert [e.seq for e in got if e] == [3, 4, 5]
    assert sub.get(0.05) is None


def test_bus_resync_when_id_too_old_or_foreign() -> None:
    bus = EventBus(ring_size=3, clock=lambda: "T")
    for _ in range(10):
        bus.publish("x")
    for last in (2, 99, -1):
        ev = bus.subscribe(last_event_id=last).get(0.1)
        assert ev is not None and ev.type == "resync" and ev.seq is None
    ev = bus.subscribe(last_event_id=8).get(0.1)
    assert ev is not None and ev.seq == 9  # exactly the missed ones, still in the ring


def test_bus_session_filter() -> None:
    bus = EventBus(clock=lambda: "T")
    sub = bus.subscribe(session="s2")
    bus.publish("a", session="s1")
    bus.publish("b", session="s2")
    bus.publish("c", session=None)
    assert [sub.get(0.1).type for _ in range(2)] == ["b", "c"]  # type: ignore[union-attr]


def test_bus_limits_and_overflow_and_close() -> None:
    bus = EventBus(max_streams=2, clock=lambda: "T")
    a, _b = bus.subscribe(), bus.subscribe()
    with pytest.raises(TooManyStreams):
        bus.subscribe()
    for _ in range(300):
        bus.publish("x")
    assert bus.subscriber_count() == 0  # both overflowed (queue 256) and were dropped
    with pytest.raises(BusClosed):
        for _ in range(300):
            a.get(0.01)
    bus.close()
    with pytest.raises(BusClosed):
        bus.subscribe()


def test_event_encoding() -> None:
    bus = EventBus(clock=lambda: "T")
    bus.publish("state", {"b": 1, "a": 2}, session="s1")
    ev = bus.subscribe(last_event_id=0).get(0.1)
    assert ev is not None
    assert ev.encode() == b'id: 1\nevent: state\ndata: {"a":2,"b":1,"session":"s1","t":"T"}\n\n'


class Stream:
    """A raw SSE reader on its own connection."""

    def __init__(
        self, run: Running, path: str = "/events", last_id: int | None = None, cookie: str | None = None
    ) -> None:
        self.conn = http.client.HTTPConnection("127.0.0.1", run.port, timeout=20)
        self.conn.putrequest("GET", path, skip_host=True)
        self.conn.putheader("Host", f"127.0.0.1:{run.port}")
        if cookie:
            self.conn.putheader("Cookie", f"cl_ui_{run.port}={cookie}")
        else:
            self.conn.putheader("Authorization", f"Bearer {run.token}")
        if last_id is not None:
            self.conn.putheader("Last-Event-ID", str(last_id))
        self.conn.endheaders()
        self.resp = self.conn.getresponse()

    def read_block(self) -> str:
        lines: list[str] = []
        while True:
            line = self.resp.fp.readline().decode("utf-8")  # type: ignore[union-attr]
            if line in ("\n", "\r\n"):
                return "".join(lines)
            if not line:
                return "".join(lines)
            lines.append(line)

    def events(self, n: int) -> list[tuple[str | None, str, str]]:
        out: list[tuple[str | None, str, str]] = []
        while len(out) < n:
            block = self.read_block()
            if not block:
                break
            if block.startswith(":"):
                continue
            fields = dict(ln.split(": ", 1) for ln in block.strip().split("\n"))
            out.append((fields.get("id"), fields["event"], fields["data"]))
        return out

    def close(self) -> None:
        self.conn.close()


def test_h7_sse_order_replay_resync(running: Running) -> None:
    s = Stream(running)
    assert s.resp.status == 200
    assert s.resp.getheader("Content-Type", "").startswith("text/event-stream")
    assert s.resp.getheader("Connection") == "close"
    assert s.resp.getheader("Cache-Control") == "no-store"
    assert s.events(1)[0][1] == "hello"
    for i in range(5):
        running.daemon.bus.publish("state", {"i": i}, session="s1")
    got = s.events(5)
    ids = [int(g[0]) for g in got if g[0]]
    assert ids == sorted(ids) and len(ids) == 5
    s.close()
    # reconnect after the third event: exactly the two missed ones
    again = Stream(running, last_id=ids[2])
    assert again.events(1)[0][1] == "hello"
    replay = again.events(2)
    assert [int(g[0]) for g in replay if g[0]] == ids[3:]
    again.close()
    # an id older than the ring
    small = EventBus(ring_size=2)
    running.daemon.bus = small
    for _ in range(5):
        small.publish("x")
    old = Stream(running, last_id=1)
    assert old.events(1)[0][1] == "hello"
    assert old.events(1)[0][1] == "resync"
    old.close()


def test_h7_ping(make_server) -> None:  # noqa: ANN001
    from copperlint.daemon.runtime import Config

    run = make_server(Config(sse_ping_s=0.2))
    s = Stream(run)
    assert s.events(1)[0][1] == "hello"
    t0 = time.monotonic()
    line = s.resp.fp.readline()  # type: ignore[union-attr]
    assert line.startswith(b": ping")
    assert time.monotonic() - t0 < 16
    s.close()


def test_sse_needs_auth_and_limits_streams(running: Running) -> None:
    assert running.request("GET", "/events", bearer=None).status == 401
    cookie, _ = running.login()
    streams = [Stream(running, cookie=cookie) for _ in range(8)]
    assert all(s.resp.status == 200 for s in streams)
    r = running.request("GET", "/events")
    assert r.status == 503 and r.json()["error"]["code"] == "too_many_streams"
    for s in streams:
        s.close()


def test_sse_bad_session_filter(running: Running) -> None:
    assert running.request("GET", "/events?session=../x").status == 400


def test_sse_bye_on_shutdown(running: Running) -> None:
    s = Stream(running)
    assert s.events(1)[0][1] == "hello"
    running.request("POST", "/api/v1/shutdown", body={})
    seen = [e[1] for e in s.events(3)]
    assert "bye" in seen
    s.close()


def test_sse_receives_session_events(running: Running) -> None:
    s = Stream(running, "/events?session=s1")
    s.events(1)
    sid = running.open_report_session()
    assert sid == "s1"
    got = s.events(1)[0]
    assert got[1] == "sessions"
    s.close()
    threading.Event().wait(0)
