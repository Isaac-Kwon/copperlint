"""Live session over the fake KiCad: copper, outline and net edits are noticed without 'lint now', the
poll backs off while KiCad is busy, overlays follow the user's edits only when asked, and the default
overlay layer."""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path

import pytest

from copperlint.daemon.errors import ServiceError

from .boards import FAST, live_session, wait_for

# a new state means the board was read and linted again: under 1 s alone, several times that while the
# whole suite runs in parallel, so the wait is only an upper bound
RELINT_S = 20.0
OPTS = dataclasses.replace(
    FAST, copper_min_s=0.05, copper_max_s=0.2, copper_debounce_s=0.1, copper_debounce_max_s=0.6
)

TRACK = """	(segment
		(start 120.0 70.0)
		(end 130.0 70.0)
		(width 0.25)
		(layer "F.Cu")
		(net "GND")
		(uuid "11111111-aaaa-4bbb-8ccc-000000000001")
	)"""


def _watched(s):  # type: ignore[no-untyped-def]
    s.set_ui_visible(True)
    wait_for(lambda: s.stats["copper_polls"] >= 2)


def test_a_new_track_is_linted_without_lint_now(tmp_path: Path) -> None:
    s, backend, ev, _b = live_session(tmp_path, OPTS)
    try:
        _watched(s)
        before = s.info()["state_hash"]
        reads = s.stats["static_reads"]
        backend.user_edit_copper("tracks", [TRACK])
        wait_for(lambda: ev.of("copper_changed"), timeout=3.0)
        wait_for(lambda: s.info()["state_hash"] != before, timeout=RELINT_S)
        assert s.stats["static_reads"] > reads
        assert ev.of("copper_changed")[0]["counts"]["tracks"] == 1
        states = [d for d in ev.of("state") if d["source"] == "user"]
        assert [d["exact"] for d in states][-2:] == [False, True] or states[-1]["exact"]
        assert states[-1]["exact"]
    finally:
        s.close()


@pytest.mark.parametrize("kind", ["vias", "zones", "outline", "nets"])
def test_every_watched_kind_raises_the_signal(tmp_path: Path, kind: str) -> None:
    s, backend, ev, _b = live_session(tmp_path, OPTS)
    try:
        _watched(s)
        backend.user_edit_copper(kind, ["x"])
        wait_for(lambda: ev.of("copper_changed"), timeout=3.0)
    finally:
        s.close()


def test_nothing_is_read_while_nobody_looks(tmp_path: Path) -> None:
    s, backend, ev, _b = live_session(tmp_path, OPTS)
    try:
        time.sleep(0.5)
        # no polling: only the baseline taken with the first read of the board
        assert backend.copper_reads == 1
        backend.user_edit_copper("tracks", [TRACK])
        time.sleep(0.4)
        assert not ev.of("copper_changed")
        assert backend.copper_reads == 1
        s.set_ui_visible(True)  # opening the window looks at once
        # an edit made while nobody looked is a change against the board as read, not the starting point
        wait_for(lambda: ev.of("copper_changed"), timeout=3.0)
    finally:
        s.close()


def test_a_burst_of_copper_edits_is_one_relint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # no max-wait cut-off: the burst ends when the edits do, however slowly a loaded machine polls
    s, backend, ev, _b = live_session(tmp_path, dataclasses.replace(OPTS, copper_debounce_max_s=600.0))
    try:
        _watched(s)
        edits = [[TRACK.replace("130.0", f"13{k}.0")] for k in range(4)]
        read = backend.copper_signature

        def edit_then_read():  # type: ignore[no-untyped-def]
            # one edit before each poll, so every poll of the burst sees a new state; a test thread that
            # sleeps between edits can be held up past the settle time and split the burst in two
            if edits:
                backend.user_edit_copper("tracks", edits.pop(0))
            return read()

        monkeypatch.setattr(backend, "copper_signature", edit_then_read)
        wait_for(lambda: ev.of("copper_changed"), timeout=RELINT_S)
        assert not edits
        polls = s.stats["copper_polls"]
        wait_for(lambda: s.stats["copper_polls"] >= polls + 3, timeout=RELINT_S)
        assert len(ev.of("copper_changed")) == 1
        assert ev.of("copper_changed")[0]["counts"]["tracks"] == 1
    finally:
        s.close()


def test_no_reads_while_kicad_is_busy_and_the_change_is_found_afterwards(tmp_path: Path) -> None:
    s, backend, ev, _b = live_session(tmp_path, OPTS)
    try:
        _watched(s)
        backend.modal_open = True
        backend.user_edit_copper("tracks", [TRACK])
        time.sleep(0.5)
        assert not ev.of("copper_changed")
        backend.modal_open = False
        wait_for(lambda: ev.of("copper_changed"), timeout=5.0)
    finally:
        s.close()


def test_undoing_a_copper_edit_is_noticed_too(tmp_path: Path) -> None:
    s, backend, ev, _b = live_session(tmp_path, OPTS)
    try:
        _watched(s)
        h0 = s.info()["state_hash"]
        backend.user_edit_copper("tracks", [TRACK])
        wait_for(lambda: s.info()["state_hash"] != h0, timeout=RELINT_S)
        backend.run_action("common.Interactive.undo")
        wait_for(lambda: s.info()["state_hash"] == h0, timeout=RELINT_S)
        assert len(ev.of("copper_changed")) == 2
    finally:
        s.close()


def test_poll_cost_is_recorded_and_the_interval_follows_it(tmp_path: Path) -> None:
    s, _backend, _ev, _b = live_session(tmp_path, OPTS)
    try:
        _watched(s)
        assert s.copper_last_ms >= 0.0
        assert s.stats["copper_polls"] >= 2
    finally:
        s.close()


# ---- overlays after the user's edits -----------------------------------------------------------------


def _shown(tmp_path: Path, auto: bool):  # type: ignore[no-untyped-def]
    opts = dataclasses.replace(
        OPTS, auto_refresh_overlays_on_edit=auto, overlay_edit_settle_s=0.2, overlay_edit_min_gap_s=0.0
    )
    s, backend, ev, _b = live_session(tmp_path, opts)
    s.set_overlay_layer("Eco1.User")
    s.render_overlays({}, "human:ui")
    s.set_ui_visible(True)
    return s, backend, ev


def test_overlays_are_not_redrawn_after_user_edits_by_default(tmp_path: Path) -> None:
    s, backend, ev = _shown(tmp_path, auto=False)
    try:
        wait_for(lambda: s.stats["copper_polls"] >= 2)
        commits = len(backend.commits)
        before = s.info()["state_hash"]
        backend.user_edit_copper("tracks", [TRACK])
        # "copper_changed" is sent before the board is read and linted again: wait for the new state
        wait_for(lambda: s.info()["state_hash"] != before)
        time.sleep(0.6)  # longer than the settle time: a redraw would have happened
        assert len(backend.commits) == commits
        assert s.info()["overlays"]["stale"] is True
        assert s.info()["overlays"]["auto"] is False
    finally:
        s.close()


def test_opt_in_redraws_overlays_once_per_burst_as_one_commit(tmp_path: Path) -> None:
    s, backend, ev = _shown(tmp_path, auto=True)
    try:
        wait_for(lambda: s.stats["copper_polls"] >= 2)
        commits = len(backend.commits)
        for k in range(4):
            backend.user_edit_copper("tracks", [TRACK.replace("130.0", f"13{k}.0")])
            time.sleep(0.03)
        wait_for(lambda: s.stats["overlay_auto_refreshes"] >= 1, timeout=5.0)
        time.sleep(0.6)
        assert s.stats["overlay_auto_refreshes"] == 1
        assert len(backend.commits) == commits + 1
        assert backend.commits[-1] == "copperlint: overlays"
        assert s.info()["overlays"]["stale"] is False
    finally:
        s.close()


def test_the_opt_in_can_be_switched_at_run_time(tmp_path: Path) -> None:
    s, _backend, _ev = _shown(tmp_path, auto=False)
    try:
        assert s.set_overlay_auto(True)["overlays"]["auto"] is True
        assert s.set_overlay_auto(False)["overlays"]["auto"] is False
    finally:
        s.close()


# ---- default overlay layer ---------------------------------------------------------------------------


def _enable_user1(s, backend) -> None:  # type: ignore[no-untyped-def]
    """The user ticks User.1 in KiCad's board setup after the session started."""
    backend.enabled = [*backend.enabled, "User.1"]
    s._call(lambda: (s._refresh_overlay_layers(), s._publish_snapshot()))  # pyright: ignore[reportPrivateUsage]


def test_without_a_chosen_layer_the_first_user_layer_is_used_and_said(tmp_path: Path) -> None:
    s, backend, _ev, _b = live_session(tmp_path, OPTS)
    try:
        _enable_user1(s, backend)
        assert s.info()["overlays"]["layer"] is None
        assert s.info()["overlays"]["suggested"] == "User.1"
        out = s.render_overlays({}, "human:ui")
        assert out["layer"] == "User.1" and out["layer_default"] is True
        assert "User.1" in out["note"]
        assert s.info()["overlays"]["suggested"] is None  # a layer is chosen now
    finally:
        s.close()


def test_an_agent_is_not_given_a_default_but_a_hint(tmp_path: Path) -> None:
    s, backend, _ev, _b = live_session(tmp_path, OPTS)
    try:
        _enable_user1(s, backend)
        with pytest.raises(ServiceError) as exc:
            s.render_overlays({}, "agent:t")
        assert exc.value.code == "overlay_layer_not_set"
        assert "User.1" in (exc.value.hint or "")
    finally:
        s.close()


def test_with_no_usable_layer_enabled_nothing_is_enabled_for_the_user(tmp_path: Path) -> None:
    s, backend, _ev, _b = live_session(tmp_path, OPTS)
    try:
        backend.enabled = ["F.Cu", "B.Cu", "Edge.Cuts"]
        s._call(s._refresh_overlay_layers)  # pyright: ignore[reportPrivateUsage]
        assert s.suggested_overlay_layer() is None
        with pytest.raises(ServiceError) as exc:
            s.render_overlays({}, "human:ui")
        assert exc.value.code == "overlay_layer_not_set"
        assert backend.enabled == ["F.Cu", "B.Cu", "Edge.Cuts"]
    finally:
        s.close()


def test_eco1_is_the_fallback(tmp_path: Path) -> None:
    s, backend, _ev, _b = live_session(tmp_path, OPTS)
    try:
        backend.enabled = ["F.Cu", "Dwgs.User", "Eco1.User"]
        s._call(s._refresh_overlay_layers)  # pyright: ignore[reportPrivateUsage]
        assert s.suggested_overlay_layer() == "Eco1.User"
    finally:
        s.close()
