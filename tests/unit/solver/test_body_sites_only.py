"""The placer and assembler hooks of the layout patterns, with hand-built bodies: ``sites_only`` tries only
the given frames, and ``run_placer patterns`` merges rigid bodies only when there is something to merge."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from assemble_helpers import FAB, RULESET, ic_cluster
from hard_boards import MM

from copperlint import placing
from copperlint.solver.assemble.body import BodyRequest, ChildBody, body_candidates, make_rel
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.config import BodySpec


def _run(**kw: Any):  # type: ignore[no-untyped-def]
    (static, pl, rt, facts), rows, ic = ic_cluster(n_caps=3)
    members = tuple(r for r in rows if r != ic)[:3]
    lead = members[0]
    body = ChildBody("b", lead, members, make_rel(pl, lead, members), {r: 0 for r in members})
    req = BodyRequest(body, None, (), sites_max=60, settle_budget=400, **kw)
    return lead, body_candidates(static, pl, rt, {}, FAB, RULESET, facts, req)


@pytest.mark.parametrize("frame", [(20 * MM, 20 * MM, 0), (30 * MM, 10 * MM, 90_000)])
def test_only_the_given_frame_is_tried(frame: tuple[int, int, int]) -> None:
    lead, cands = _run(sites_only=(frame,))
    assert [c.frame for c in cands] == [frame]
    assert cands[0].poses[lead] == frame


def test_a_frame_that_does_not_fit_gives_no_candidate() -> None:
    _, cands = _run(sites_only=((-500 * MM, 0, 0),))
    assert cands == ()


APPROVED = {"layout_patterns": [{"id": "a", "kind": "array", "status": "approved"}]}
BODY = BodySpec("pattern:a", "/u1", ("/u1", "/r1"))


def _fake_constraint(monkeypatch: pytest.MonkeyPatch) -> list[tuple[BodySpec, ...]]:
    seen: list[tuple[BodySpec, ...]] = []

    def pattern_bodies(static: Any, placement: Any, intent: Any, existing: tuple[BodySpec, ...]) -> Any:
        seen.append(tuple(existing))
        return (BODY,), ("b: left out",)

    monkeypatch.setattr(
        placing, "_pattern_constraint", lambda: SimpleNamespace(pattern_bodies=pattern_bodies)
    )
    return seen


def test_rigid_bodies_join_the_config(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _fake_constraint(monkeypatch)
    other = BodySpec("asm", "/c1", ("/c1",))
    cfg, notes = placing.with_pattern_bodies(None, None, APPROVED, PlaceConfig(bodies=(other,)), "rigid")  # type: ignore[arg-type]
    assert cfg.bodies == (other, BODY) and notes == ("b: left out",) and seen == [(other,)]


@pytest.mark.parametrize(
    ("intent", "patterns"),
    [
        (APPROVED, "off"),
        ({}, "rigid"),
        ({"layout_patterns": [{"id": "a", "kind": "array", "status": "proposed"}]}, "rigid"),
    ],
)
def test_the_config_is_untouched(
    monkeypatch: pytest.MonkeyPatch, intent: dict[str, Any], patterns: str
) -> None:
    seen = _fake_constraint(monkeypatch)
    cfg = PlaceConfig()
    got, notes = placing.with_pattern_bodies(None, None, intent, cfg, patterns)  # type: ignore[arg-type]
    assert got is cfg and notes == () and not seen


def test_an_unknown_mode_is_refused() -> None:
    with pytest.raises(ValueError, match="patterns"):
        placing.with_pattern_bodies(None, None, {}, PlaceConfig(), "loose")  # type: ignore[arg-type]
