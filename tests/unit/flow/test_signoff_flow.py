"""DRC exclusion matching, sign-off staleness and the sign-off stage."""

from __future__ import annotations

from dataclasses import replace

from copperlint.flow.model import evaluate
from copperlint.flow.signoff import DrcExclusion, Signoff, drc_items, match_exclusions, open_hard

from .test_flow_model import DONE, flow, stage


def _items(order: tuple[str, ...]) -> list[dict[str, object]]:
    violations = [{"id": i, "rule": "DRC-clearance", "tier": "HARD", "refs": ["U1"]} for i in order]
    uuids = {"DRC-clearance:a": ["u1", "u2"], "DRC-clearance:b": ["u3"]}
    details = {"items": {i: {"type": "clearance", "uuids": uuids[i]} for i in order}}
    return drc_items(violations, details)


def _excluded(ident: str, items: tuple[str, ...]) -> DrcExclusion:
    return DrcExclusion(ident, "clearance", ("U1",), items, "A. Person", "2026-12-01T00:00:00Z", "why")


def test_an_exclusion_follows_its_items_when_the_id_shifts() -> None:
    items = _items(("DRC-clearance:a", "DRC-clearance:b"))
    matched, stale = match_exclusions(items, [_excluded("DRC-clearance:old", ("u2", "u1"))])
    assert list(matched) == ["DRC-clearance:a"] and not stale
    # an id that now names another item does not carry the exclusion to it
    matched, stale = match_exclusions(items, [_excluded("DRC-clearance:b", ("u1", "u2"))])
    assert list(matched) == ["DRC-clearance:a"] and not stale


def test_an_exclusion_that_matches_nothing_is_stale() -> None:
    items = _items(("DRC-clearance:b",))
    gone = _excluded("DRC-clearance:a", ("u1", "u2"))
    assert match_exclusions(items, [gone]) == ({}, [gone])
    assert open_hard(items, [gone]) == (1, 0)


def test_the_check_stage_passes_when_every_hard_item_is_excluded() -> None:
    items = _items(("DRC-clearance:b",))
    hard, excluded = open_hard(items, [_excluded("DRC-clearance:b", ("u3",))])
    out = flow(replace(DONE, drc_hard=hard, drc_excluded=excluded))
    assert stage(out, "check")["status"] == "done"
    assert "1 error excluded" in stage(out, "check")["summary"]


def test_a_signoff_is_stale_after_a_change_and_says_why() -> None:
    signed = Signoff("A. Person", "2026-12-01T00:00:00Z", "sha256:s", "sha256:a")
    now = replace(DONE, signoff=signed, state_hash="sha256:s", attestations_hash="sha256:a")
    out = flow(now)
    assert stage(out, "signoff")["status"] == "done" and out["signoff"]["current"] is True
    moved = evaluate(replace(now, state_hash="sha256:t"))
    assert moved["signoff"]["stale_reason"] == "board_or_intent_changed"
    attested = evaluate(replace(now, attestations_hash="sha256:b"))
    assert attested["signoff"]["stale_reason"] == "attestations_changed"
    assert stage(attested, "signoff")["status"] == "optional" and attested["current"] is None
