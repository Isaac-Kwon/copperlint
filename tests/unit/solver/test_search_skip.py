"""A site search with a ring mask visits only the candidates the mask keeps, yet ends exactly as the search
that asks the prefilter for every candidate: the same site, status, check count, and the same polls of
``stop`` (count included), also when the enumeration limit or a stop lands inside a skipped run."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import board_facts_provider, default_ruleset, load_fab, load_intent
from copperlint.rules.base import Move
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.legalise import STOP_POLL, Site, search_site

ROOT = Path(__file__).resolve().parents[3]
BOARD = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))[-1]


@cache
def _ev() -> Evaluator:
    text = BOARD.read_text(encoding="utf-8")
    read = parse_board(text)
    intent = load_intent(None)
    facts = dict(board_facts_provider(text, read)(read.static, read.placement, read.routing, intent))
    return Evaluator(
        read.static, read.placement, read.routing, intent, load_fab(None), default_ruleset(), facts
    )


def _run(
    ev: Evaluator, row: int, keep: Callable[[int, int, int], bool], *, masked: bool, **kw: object
) -> tuple[Site, int]:
    rots: Sequence[int] = kw.pop("rots")  # type: ignore[assignment]
    polls = 0
    stop_at = kw.pop("stop_at")

    def stop() -> bool:
        nonlocal polls
        polls += 1
        return stop_at is not None and polls >= stop_at  # type: ignore[operator]

    def mask(pts: Sequence[tuple[int, int]]) -> Sequence[int] | None:
        return bytes(int(keep(x, y, rot)) for x, y in pts for rot in rots)

    site = search_site(
        ev,
        row,
        rots=rots,
        prefilter=keep,
        ring_mask=mask if masked else None,
        stop=stop,
        **kw,  # type: ignore[arg-type]
    )
    return site, polls


@given(
    row=st.integers(0, 40),
    density=st.sampled_from([0, 3, 50, 997]),
    salt=st.integers(0, 10_000),
    spacing=st.sampled_from([250_000, 1_000_000, 3_000_000]),
    n_rots=st.integers(1, 4),
    max_enum=st.one_of(st.none(), st.integers(1, 3 * STOP_POLL)),
    ring_end=st.one_of(st.none(), st.tuples(st.integers(0, 6), st.integers(-1, 1))),
    max_checks=st.integers(1, 40),
    stop_at=st.one_of(st.none(), st.integers(1, 3)),
    on_own=st.booleans(),
)
def test_masked_search_ends_as_the_unmasked_one(
    row: int,
    density: int,
    salt: int,
    spacing: int,
    n_rots: int,
    max_enum: int | None,
    ring_end: tuple[int, int] | None,
    max_checks: int,
    stop_at: int | None,
    on_own: bool,
) -> None:
    ev = _ev().fork()
    row %= ev.n
    x0, y0, rot0, side = ev.pose(row)
    if salt % 2:  # parked beyond the edge: sites near the centre lower HARD, so searches find one
        ev.apply(Move((row,), (x0 + 400_000_000,), (y0,), (rot0,), (side,)))
    rots = [rot0, 90_000, 180_000, 270_000][:n_rots]
    if ring_end is not None:  # the limit right at the end of a ring (where the last skipped run ends)
        max_enum = max(1, (2 * ring_end[0] + 1) ** 2 * n_rots + ring_end[1])
    centre = (x0, y0) if on_own else (x0 + spacing // 2, y0 - spacing)

    def keep(x: int, y: int, rot: int) -> bool:
        return (x // 1000 * 7 + y // 1000 * 13 + rot + salt) % 1000 < density

    kw = {
        "centre": centre,
        "rots": rots,
        "spacing": spacing,
        "rings": 40,
        "max_checks": max_checks,
        "max_enum": max_enum,
        "stop_at": stop_at,
        "shaping_scale": 0.0,
    }
    fast = _run(ev, row, keep, masked=True, **dict(kw))
    slow = _run(ev, row, keep, masked=False, **dict(kw))
    assert fast == slow


def test_the_own_pose_is_found_in_clear_mode_even_when_the_mask_drops_it() -> None:
    ev = _ev()
    x0, y0, rot0, _ = ev.pose(0)
    site = search_site(
        ev,
        0,
        centre=(x0 - 2_000_000, y0),
        rots=[rot0],
        spacing=1_000_000,
        rings=5,
        ring_mask=lambda pts: bytes(len(pts)),
        max_checks=10,
        clear={},
    )
    assert site.status == "found" and site.pose == (x0, y0, rot0)


def test_the_limit_reached_in_a_skipped_run_ends_the_search_as_budget() -> None:
    """Ring 0 holds two candidates: the first is kept and lowers HARD, the second is skipped by the mask and
    is the one past the limit, so the ring's site is never returned."""
    ev = _ev().fork()
    x0, y0, rot0, side = ev.pose(0)
    ev.apply(Move((0,), (x0 + 400_000_000,), (y0,), (rot0,), (side,)))
    rots = [rot0, (rot0 + 90_000) % 360_000]

    def keep(x: int, y: int, rot: int) -> bool:
        return rot == rot0

    for max_enum, want in ((1, "budget"), (2, "found")):
        kw = {"centre": (x0, y0), "rots": rots, "spacing": 1_000_000, "rings": 3, "max_checks": 10}
        kw |= {"max_enum": max_enum, "stop_at": None, "shaping_scale": 0.0}
        fast = _run(ev, 0, keep, masked=True, **dict(kw))
        assert fast == _run(ev, 0, keep, masked=False, **dict(kw))
        assert fast[0].status == want
