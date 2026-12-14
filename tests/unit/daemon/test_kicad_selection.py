"""A live session over the fake KiCad: the schematic question, the selection read on request, the echo of
copperlint's own select, and selecting a plan cluster."""

from __future__ import annotations

from pathlib import Path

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


def test_a_part_of_the_own_selection_is_marked_ui(tmp_path: Path) -> None:
    s, backend, events, _board = live_session(tmp_path)
    try:
        s.set_ui_visible(True)
        s.select([], ["C1", "C2"], None, False)
        wait_for(lambda: events.of("selection"))
        backend.selected = backend.selected[:1]
        wait_for(lambda: len(events.of("selection")) == 2)
        assert [e["origin"] for e in events.of("selection")] == ["ui", "ui"]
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
