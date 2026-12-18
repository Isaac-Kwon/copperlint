"""While a transaction is open, every window write of the intent is refused before anything is written."""

from __future__ import annotations

from typing import Any

import pytest

from .test_review_routes import ROUTES, WHO
from .test_window_tools import PLAN, Window, win

__all__ = ["win"]

AGENT = "agent:test"

WRITES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("/intent/approve", {"refs": [], "all_proposed": True}),
    ("/intent/fab", {"profile": None}),
    ("/intent/found-placement", {"mode": "ignore"}),
    ("/intent/merge", {"text": PLAN, "write": True}),
    ("/intent/fact-override", {"on": {"net": "x"}, "field": "plane_net", "value": True, "reason": "r"}),
    ("/intent/fact-override/remove", {"ref": "fact_overrides/OVR_1"}),
    ("/attest", {"item": "x", "verdict": "pass"}),
    *ROUTES,
)


def _session(win: Window) -> Any:
    return win.run.daemon.get_session(win.sid)


def _files(win: Window) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in win.intent.parent.iterdir() if p.is_file()}


@pytest.mark.parametrize(("path", "body"), WRITES)
def test_an_intent_write_waits_for_the_transaction(win: Window, path: str, body: dict[str, Any]) -> None:
    assert win.post("/intent/merge", {"text": PLAN, "write": True}).status == 200
    before = _files(win)
    _session(win).begin(None, AGENT)
    r = win.post(path, {**body, "by": WHO})
    assert r.status == 409 and r.json()["error"]["code"] == "transaction_open", r.body
    assert _files(win) == before


def test_a_dry_merge_still_reads_and_the_write_works_after_rollback(win: Window) -> None:
    _session(win).begin(None, AGENT)
    assert win.post("/intent/merge", {"text": PLAN, "write": False}).status == 200
    _session(win).rollback(AGENT)
    assert win.post("/intent/merge", {"text": PLAN, "write": True}).status == 200


def test_an_intent_file_edited_outside_waits_for_the_transaction(win: Window) -> None:
    assert win.post("/intent/merge", {"text": PLAN, "write": True}).status == 200
    s = _session(win)
    s._watch_files(0.0)  # pyright: ignore[reportPrivateUsage]
    seen = s._intent_sig  # pyright: ignore[reportPrivateUsage]
    s.begin(None, AGENT)
    with win.intent.open("a", encoding="utf-8") as f:
        f.write("\n# edited in an editor while the step is open\n")
    s._watch_files(1.0)  # pyright: ignore[reportPrivateUsage]
    assert s._intent_sig == seen  # pyright: ignore[reportPrivateUsage]
    s.rollback(AGENT)
    s._watch_files(2.0)  # pyright: ignore[reportPrivateUsage]
    assert s._intent_sig != seen  # pyright: ignore[reportPrivateUsage]
