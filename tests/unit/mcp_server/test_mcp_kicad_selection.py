"""``get_components selected`` and ``select_in_kicad`` by cluster and sheet, over the fake session."""

from __future__ import annotations

from conftest import Env

from copperlint.daemon.service import SessionSpec


def _live(env: Env) -> None:
    env.daemon.open_session(SessionSpec(mode="live", kicad_socket="x"))


def test_selected_components_are_what_is_picked_in_kicad(env: Env) -> None:
    c = env.client()
    _live(env)
    out = c.ok("get_components", selected=True)
    assert out == {**out, "components": [], "selection": {**out["selection"], "parts": 0}}
    env.boards[0].picked = ["C2", "U1"]
    out = c.ok("get_components", selected=True)
    assert [x["ref"] for x in out["components"]] == ["C2", "U1"]
    assert out["selection"]["source"] == "kicad" and out["selection"]["schematic_open"] is True
    assert "selection" not in c.ok("get_components")
    c.err("get_components", "invalid_arguments", selected="yes")


def test_selected_needs_a_live_session(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    c.err("get_components", "unavailable", selected=True)


def test_select_by_cluster_and_sheet(env: Env) -> None:
    c = env.client()
    _live(env)
    out = c.ok("select_in_kicad", cluster="pwr", sheet="aaaa")
    assert env.boards[0].narrowed == ("pwr", "aaaa")
    assert out["sheets"] == [{"sheet": "aaaa", "n": 1}, {"sheet": "bbbb", "n": 2}]
    c.err("select_in_kicad", "invalid_arguments", cluster="!")
    c.err("select_in_kicad", "invalid_arguments", sheet="aaaa")
