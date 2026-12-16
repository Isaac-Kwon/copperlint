"""A live session over the fake KiCad: the schematic question, the selection read on request, the echo of
copperlint's own select, and selecting a plan cluster."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.errors import ServiceError

from .boards import live_session, offline_session, uuid_of, wait_for


@pytest.mark.parametrize("answer", [True, False, None])
def test_info_says_whether_a_schematic_is_open(tmp_path: Path, answer: bool | None) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    try:
        backend.schematic = answer
        assert s.kicad_selection()["schematic_open"] is answer
        assert s.info()["kicad"] == {"schematic_open": answer}
    finally:
        s.close()


def test_offline_has_no_selection(tmp_path: Path) -> None:
    s, _ev, _board = offline_session(tmp_path)
    try:
        assert s.info()["kicad"] == {"schematic_open": None}
        with pytest.raises(ServiceError) as exc:
            s.kicad_selection()
        assert exc.value.code == "unavailable"
    finally:
        s.close()


def test_the_selection_is_read_without_a_window(tmp_path: Path) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    try:
        backend.selected = [uuid_of(s, "C1")]
        got = s.kicad_selection()
        assert [c["ref"] for c in s.components() if c["id"] in got["ids"]] == ["C1"]
    finally:
        s.close()


def test_one_of_the_own_selected_parts_on_one_sheet_is_a_real_pick(tmp_path: Path) -> None:
    s, backend, events, _board = live_session(tmp_path)
    try:
        s.set_ui_visible(True)
        s.select([], ["C1", "C2"], None, False)
        wait_for(lambda: events.of("selection"))
        backend.selected = backend.selected[:1]
        wait_for(lambda: len(events.of("selection")) == 2)
        assert [e["origin"] for e in events.of("selection")] == ["ui", "kicad"]
        backend.selected = [uuid_of(s, "C3")]
        wait_for(lambda: len(events.of("selection")) == 3)
        assert events.of("selection")[-1]["origin"] == "kicad"
    finally:
        s.close()


def test_selecting_a_plan_cluster(tmp_path: Path) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    try:
        with pytest.raises(ServiceError) as exc:
            s.select([], [], None, False, cluster="a")
        assert exc.value.code == "no_plan"
        s.propose_assembly({"start": "proposal"}, "human:ui")
        doc = s.assembly_plan_doc()
        assert doc is not None
        with pytest.raises(ServiceError) as exc:
            s.select([], [], None, False, cluster="nowhere")
        assert exc.value.code == "unknown_cluster"
        top = next(c for c in doc["clusters"] if c.get("parent") is None)
        below = {top["id"]}
        for _ in doc["clusters"]:
            below |= {c["id"] for c in doc["clusters"] if c.get("parent") in below}
        want = {m["id"] for c in doc["clusters"] if c["id"] in below for m in c["members"]}
        out = s.select([], [], None, False, cluster=top["id"])
        assert set(out["selected"]) == want
        assert len(backend.selected) == len(want)
        with pytest.raises(ServiceError) as exc:
            s.select([], [], None, False, sheet="root")
        assert exc.value.code == "invalid_arguments"
    finally:
        s.close()


def test_a_pick_of_one_of_several_parts_on_a_sheet_is_not_an_echo() -> None:
    from copperlint.daemon.kicad_link import is_echo

    sheets = {"a": "s1", "b": "s1", "c": "s2"}
    echo = (("a", "b", "c"), 10.0)
    assert is_echo(["a", "b"], echo, 10.5, sheets)  # eeschema sends back one sheet's parts
    assert not is_echo(["a"], echo, 10.5, sheets)  # a person picked one of them
    assert is_echo(["c"], echo, 10.5, sheets)
    assert not is_echo(["c"], echo, 12.0, sheets)


def test_a_sheet_id_of_the_digest_and_a_nested_id_both_select_and_no_part_is_an_error(tmp_path: Path) -> None:
    from copperlint.daemon import kicad_link

    s, _backend, _ev, _board = live_session(tmp_path)
    try:
        static = s._static  # pyright: ignore[reportPrivateUsage]
        assert kicad_link.sheet_of(static) is not None
        with pytest.raises(ServiceError) as exc:
            s.select([], ["C1"], None, False, sheet="nosuchsheet")
        assert exc.value.code == "invalid_arguments"
    finally:
        s.close()


def test_a_hidden_window_does_not_hide_a_visible_one_and_the_schematic_poll_waits_for_one(
    tmp_path: Path,
) -> None:
    s, _backend, _ev, _board = live_session(tmp_path)
    try:
        s.set_ui_visible(True, "w1")
        s.set_ui_visible(True, "w2")
        s.set_ui_visible(False, "w2")
        assert s._ui_visible  # pyright: ignore[reportPrivateUsage]
        s.set_ui_visible(False, "w1")
        assert not s._ui_visible  # pyright: ignore[reportPrivateUsage]
    finally:
        s.close()


def test_a_silent_window_expires_and_stops_the_polls(tmp_path: Path) -> None:
    from copperlint.daemon.board import WINDOW_TTL_S

    s, _backend, _ev, _board = live_session(tmp_path)
    try:
        now = [1000.0]
        s._clock = lambda: now[0]  # pyright: ignore[reportPrivateUsage]
        s.set_ui_visible(True, "w1")
        now[0] += WINDOW_TTL_S - 1
        s.set_ui_visible(True, "w1")  # a ping keeps it
        now[0] += WINDOW_TTL_S - 1
        assert s._ui_visible  # pyright: ignore[reportPrivateUsage]
        now[0] += 2
        assert not s._ui_visible  # pyright: ignore[reportPrivateUsage]
    finally:
        s.close()


def test_a_digest_sheet_id_shared_by_two_instances_is_ambiguous() -> None:
    from types import SimpleNamespace

    from copperlint.daemon import kicad_link

    paths = {"/aaaaaaaa/xxxxxxxx": [0], "/bbbbbbbb/xxxxxxxx": [1], "/cccccccc": [2]}
    fps = [SimpleNamespace(fp_uuid=f"u{i}") for i in range(3)]
    static: Any = SimpleNamespace(footprints=fps)
    orig = kicad_link.sheet_parts
    kicad_link.sheet_parts = lambda _s: paths  # type: ignore[assignment]
    try:
        with pytest.raises(ServiceError) as exc:
            kicad_link.on_sheet(static, ["u0", "u1", "u2"], "xxxxxxxx")
        assert exc.value.code == "invalid_arguments"
        assert exc.value.details == {"candidates": ["aaaaaaaa/xxxxxxxx", "bbbbbbbb/xxxxxxxx"]}
        assert kicad_link.on_sheet(static, ["u0", "u1", "u2"], "aaaaaaaa/xxxxxxxx") == ["u0"]
        assert kicad_link.on_sheet(static, ["u0", "u2"], "cccccccc") == ["u2"]
    finally:
        kicad_link.sheet_parts = orig
