"""DRC exclusions, attestation and sign-off over HTTP: a person's actions in the window only."""

from __future__ import annotations

import pytest

from copperlint.intent.lint import loads_intent

from .test_window_tools import Window, win  # noqa: F401  (the fixture)

ROUTES = (
    ("GET", "/signoff"),
    ("POST", "/signoff"),
    ("POST", "/attest"),
    ("GET", "/drc/items"),
    ("POST", "/drc/exclude"),
    ("POST", "/drc/unexclude"),
)


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_the_daemon_token_is_refused(win: Window, method: str, path: str) -> None:  # noqa: F811
    r = win.run.request(method, win.url(path), body={} if method == "POST" else None)
    assert r.status == 403, r.body


def test_attest_then_sign_off_then_attest_again(win: Window) -> None:  # noqa: F811
    page = win.get(win.url("/signoff")).json()
    assert page["signoff"] is None and page["manual"]
    first, second = page["manual"][0]["item"], page["manual"][1]["item"]

    r = win.post(win.url("/attest"), {"item": first, "verdict": "pass", "by": "Claude"})
    assert r.status == 400, r.body
    r = win.post(win.url("/attest"), {"item": first, "verdict": "pass", "by": "A. Person"})
    assert r.status == 200, r.body
    att = loads_intent(win.intent.read_text(encoding="utf-8"))["attestations"][-1]
    assert (att["item"], att["state_hash"]) == (first, page["state_hash"])

    r = win.post(win.url("/signoff"), {"by": "A. Person", "state_hash": "sha256:" + "0" * 64})
    assert r.status != 200
    now = win.get(win.url("/signoff")).json()
    r = win.post(win.url("/signoff"), {"by": "A. Person", "state_hash": now["state_hash"]})
    assert r.status == 200 and r.json()["signoff"]["current"] is True, r.body

    r = win.post(win.url("/attest"), {"item": second, "verdict": "waived", "by": "A. Person"})
    assert r.status == 200, r.body
    after = win.get(win.url("/signoff")).json()["signoff"]
    assert after["stale_reason"] == "attestations_changed"


def test_an_exclusion_needs_an_item_of_a_drc_run(win: Window) -> None:  # noqa: F811
    r = win.post(win.url("/drc/exclude"), {"id": "DRC-x:0", "reason": "why", "by": "A. Person"})
    assert r.status == 400, r.body
    assert win.get(win.url("/drc/items")).json()["run"] is False
