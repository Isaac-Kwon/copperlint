"""The placement colour map over a real board session (a fake KiCad under it): the answer is read only, the
refusals, the hand draft, the evaluator cache and the stub."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError

from .hand_support import AGENT, LEAF, PERSON, draft, hand_session, members, state_hash


@pytest.fixture
def hs(tmp_path: Path) -> Iterator[BoardSession]:
    s, _be, _board = hand_session(tmp_path)
    try:
        yield s
    finally:
        s.close()


def a_ref(s: BoardSession) -> str:
    return str(members(s)[0]["key"])


def small(ref: str, **extra: Any) -> dict[str, Any]:
    return {"ref": ref, "radius_nm": 2_000_000, "pitch_nm": 1_000_000, "exact_cells": 2, **extra}


def test_map_body_is_ints_and_session_tagged(hs: BoardSession) -> None:
    out = hs.placement_map(small(a_ref(hs)), PERSON)
    assert out["session"] == hs.sid and out["schema"] == "copperlint/placement-map@0"
    assert len(out["state"]) == out["nx"] * out["ny"] == len(out["colour"]) == len(out["ds"])
    assert out["spent_exact"] <= 2 and out["hard_drift"] == 0
    assert "draft_hash" not in out


def test_same_state_gives_the_same_map(hs: BoardSession) -> None:
    ref = a_ref(hs)
    assert hs.placement_map(small(ref), PERSON) == hs.placement_map(small(ref), AGENT)


def test_evaluator_is_cached_per_state(hs: BoardSession) -> None:
    hs.placement_map(small(a_ref(hs)), PERSON)
    first = hs._map_ev  # pyright: ignore[reportPrivateUsage]
    hs.placement_map(small(a_ref(hs), pitch_nm=500_000), PERSON)
    assert hs._map_ev is first  # pyright: ignore[reportPrivateUsage]


def test_stale_hash_is_refused(hs: BoardSession) -> None:
    with pytest.raises(ServiceError) as ei:
        hs.placement_map(small(a_ref(hs), expected_state_hash="sha256:" + "0" * 64), PERSON)
    assert ei.value.code == "stale_state"


def test_unknown_part_and_bad_pitch(hs: BoardSession) -> None:
    with pytest.raises(ServiceError) as ei:
        hs.placement_map(small("NOPE9"), PERSON)
    assert ei.value.code == "unknown_component"
    with pytest.raises(ServiceError) as ei:
        hs.placement_map(small(a_ref(hs), pitch_nm=123), PERSON)
    assert ei.value.code == "invalid_arguments"


def test_cluster_and_actions_go_together(hs: BoardSession) -> None:
    with pytest.raises(ServiceError) as ei:
        hs.placement_map(small(a_ref(hs), cluster=LEAF), PERSON)
    assert ei.value.code == "invalid_arguments"


def test_an_agent_cannot_send_a_hand_draft(hs: BoardSession) -> None:
    acts = draft(hs, [a_ref(hs)])
    with pytest.raises(ServiceError) as ei:
        hs.placement_map(small(a_ref(hs), cluster=LEAF, actions=acts), AGENT)
    assert ei.value.code == "person_only"


def test_hand_draft_map_is_for_the_draft_and_never_writes(hs: BoardSession) -> None:
    keys = [m["key"] for m in members(hs)]
    before = state_hash(hs)
    out = hs.placement_map(small(keys[0], cluster=LEAF, actions=draft(hs, keys)), PERSON)
    assert out["draft_hash"] == out["state_hash"] != before
    assert state_hash(hs) == before


def test_hand_scope_refusal(hs: BoardSession) -> None:
    other = {"tool": "move_to", "args": {"id": "fp:not-a-member", "x_mm": 1.0, "y_mm": 1.0, "rot_deg": 0}}
    with pytest.raises(ServiceError) as ei:
        hs.placement_map(small(a_ref(hs), cluster=LEAF, actions=[other]), PERSON)
    assert ei.value.code == "hand_scope"


def test_the_stub_map_has_the_window_fields() -> None:
    from types import SimpleNamespace

    from copperlint.daemon.stub import StubSession

    out = StubSession.placement_map(SimpleNamespace(sid="s1"), {"ref": "U1"}, PERSON)  # type: ignore[arg-type]
    assert out["nx"] * out["ny"] == len(out["state"]) == len(out["colour"]) == 6
    assert out["ref"] == "U1" and out["here"] == 1
