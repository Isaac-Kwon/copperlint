"""``net_signals`` through the planner's propose tool: proposed entries only, a basis per number, a cited
datasheet basis, a victim's band and tolerance from a datasheet only, and no approval by the planner."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from golden_slices import committed_boards
from test_planner_tools import Ctx, fixed_clock, intent_doc, make_ctx, propose  # noqa: F401

from copperlint.daemon import planner


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[Ctx]:
    yield from make_ctx(tmp_path, committed_boards()["n0183to2k"].read_text(encoding="utf-8"))


def two_nets(x: Ctx) -> tuple[str, str]:
    text = x.board.read_text(encoding="utf-8")
    names = sorted({n for n in re.findall(r'\(net (?:\d+ )?"([^"]+)"\)', text) if n})
    return names[0], names[1]


def record(nets: list[str], **over: Any) -> dict[str, Any]:
    e: dict[str, Any] = {
        "id": "SIG_A",
        "nets": nets,
        "role": "aggressor",
        "edge_rise_ps": 2000,
        "swing_mv": 3300,
        "basis": {"edge_rise_ps": "heuristic", "swing_mv": "heuristic"},
    }
    e.update(over)
    return e


def one(x: Ctx, e: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return propose(x, entries=[{"section": "net_signals", "entry": e}], **kw)["results"][0]


def test_a_heuristic_record_is_proposed_never_approved(ctx: Ctx) -> None:
    a, _ = two_nets(ctx)
    row = one(ctx, record([a]))
    assert row["state"] == "proposed" and row["ref"] == "net_signals/SIG_A"
    saved = intent_doc(ctx)["net_signals"][0]
    assert saved["status"] == "proposed" and saved["provenance"]["by"] == "ai"
    assert "approved_by" not in saved["provenance"]
    assert planner.intent_hash_of(intent_doc(ctx))


def test_a_claim_of_approval_is_refused_and_nothing_is_written(ctx: Ctx) -> None:
    a, _ = two_nets(ctx)
    err = ctx.c.err(
        "propose_intent",
        "intent_refused",
        session=ctx.sid,
        entries=[{"section": "net_signals", "entry": record([a], status="approved")}],
    )
    assert err["details"]["reasons"] and not ctx.intent.exists()


def test_a_number_without_a_basis_or_a_cited_datasheet_basis_is_refused(ctx: Ctx) -> None:
    a, _ = two_nets(ctx)
    row = one(ctx, record([a], basis={"edge_rise_ps": "heuristic"}))
    assert row["state"] == "refused" and "signal-basis-missing" in row["reasons"][0]
    row = one(ctx, record([a], basis={"edge_rise_ps": "datasheet", "swing_mv": "heuristic"}))
    assert row["state"] == "refused" and "signal-cite-missing" in row["reasons"][0]
    ok = record(
        [a],
        basis={"edge_rise_ps": "datasheet", "swing_mv": "heuristic"},
        cite={"edge_rise_ps": "driver datasheet p. 7"},
    )
    assert one(ctx, ok)["state"] == "proposed"


def test_a_victim_field_is_refused_without_a_datasheet_basis(ctx: Ctx) -> None:
    a, _ = two_nets(ctx)
    guess = {
        "id": "SIG_V",
        "nets": [a],
        "role": "victim",
        "noise_tolerance_uv": 40,
        "basis": {"noise_tolerance_uv": "heuristic"},
    }
    row = one(ctx, guess)
    assert row["state"] == "refused" and "signal-victim-guess" in row["reasons"][0]
    sheet = {
        **guess,
        "basis": {"noise_tolerance_uv": "datasheet"},
        "cite": {"noise_tolerance_uv": "ADC datasheet, half an LSB, section 8.2"},
    }
    assert one(ctx, sheet)["state"] == "proposed"
    bare = {"id": "SIG_V2", "nets": [a], "role": "victim"}  # no number: an intolerant victim
    assert one(ctx, bare)["state"] == "proposed"


def test_a_record_that_names_no_net_is_refused(ctx: Ctx) -> None:
    row = one(ctx, record(["NO_SUCH_NET_ON_THE_BOARD"]))
    assert row["state"] == "refused" and "unknown-net" in row["reasons"][0]
