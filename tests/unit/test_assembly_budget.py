"""The staged assembly stops each step on its work budget, so a slow or loaded machine gives the same board;
the wall-clock safety stop only cuts a run gone astray, and a step it cut says so in the card, the step log,
the summary and the ``auto`` result."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from assembly_support import FIXTURES, stripped_text

from copperlint.assembling import TIME_NOTE, Assembler, AssemblyError, card_id, prep_key
from copperlint.core.model import Placement

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.assembly.memory import MemoryBackend  # noqa: E402

WORK: dict[str, Any] = {
    "op": "params",
    "params": {
        "split": {"stage_budget": 3000},
        "place": {"k": 3, "sites_max": 60, "settle_budget": 800},
        "work": {"fill_budget": 4000, "refine_budget": 4000, "part_budget": 0},
    },
}
"""Small work budgets (a quick test) and the default safety stops."""


class FastClock:
    """A clock that moves ``tick`` seconds on every read: a machine that much slower per poll."""

    def __init__(self, tick: float) -> None:
        self.t = 0.0
        self.tick = tick

    def __call__(self) -> float:
        self.t += self.tick
        return self.t


def _board(tmp_path: Path) -> Path:
    out = tmp_path / FIXTURES["i2c-moisture-sensor"].name
    src = FIXTURES["i2c-moisture-sensor"].read_text(encoding="utf-8")
    out.write_text(stripped_text(src), encoding="utf-8", newline="")
    return out


Run = tuple[list[dict[str, Any]], Any, MemoryBackend, list[str]]


def _run(board: Path, clock: Callable[[], float]) -> Run:
    be = MemoryBackend.load(board)
    asm = Assembler(be, clock=clock)
    asm.propose(start="proposal", replace=False, ops=[WORK], expected=None, dry_run=False)
    cards: list[dict[str, Any]] = []
    capped: list[str] = []
    for _ in range(300):
        card = asm.card()
        if card["status"] != "ready":
            break
        cards.append(card)
        res = asm.auto(1)
        capped += res["time_capped"]
        if res["stopped"] not in ("max_steps", "done"):
            break
    return cards, asm.summary(), be, capped


def _poses(be: MemoryBackend) -> list[tuple[int, int, int, int]]:
    pl = be.placement
    return [(int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]), int(pl.side[i])) for i in range(pl.n)]


def test_a_slow_machine_gives_the_same_board(tmp_path: Path) -> None:
    board = _board(tmp_path)
    cards, summary, be, capped = _run(board, time.monotonic)
    slow = FastClock(0.01)  # every clock read 10 ms later: far slower than any real machine per poll
    cards2, summary2, be2, capped2 = _run(board, slow)
    # the run took longer than the stage and fill time caps the runner had before (30 s), on the slow clock
    assert slow.t > 60
    assert capped == capped2 == [] and "time_capped" not in summary
    assert not any(c["time_capped"] for c in cards)
    assert [c["step_id"] for c in cards] == [c["step_id"] for c in cards2]
    assert cards == cards2 and summary == summary2
    assert _poses(be) == _poses(be2) and be.commits == be2.commits
    assert be.report()["body"] == be2.report()["body"]


def test_the_safety_stop_flags_what_it_cut(tmp_path: Path) -> None:
    # every clock read an hour later: each step's safety stop (3600 s) is over at once
    cards, summary, be, capped = _run(_board(tmp_path), FastClock(3600.0))
    cut = [c for c in cards if c["time_capped"]]
    assert cut and capped
    assert all(c["note"].startswith(TIME_NOTE) for c in cut)
    assert {c["phase"] for c in cut} >= {"stage", "fill"}
    # a cut step is still committed (it is never worse on HARD: the gate rolls that back), but flagged
    log = (be.read_plan() or {})["progress"]["log"]
    flagged = [e["step_id"] for e in log if e.get("time_capped")]
    assert flagged == capped
    assert all(e["result"] == "committed" for e in log if e.get("time_capped"))
    assert summary["time_capped"]["steps"] == len(capped)
    assert summary["time_capped"]["last"] == capped[-5:]


def _nudged(be: MemoryBackend) -> Placement:
    """The board with its first part 1 mm right (a person's move, undone by putting ``be.placement`` back)."""
    pl = be.placement
    x = pl.x.copy()
    x[0] += 1_000_000
    return Placement(x, pl.y, pl.rot, pl.side, pl.locked, pl.outline)


def _set(be: MemoryBackend, pl: Placement) -> None:
    be.placement = pl
    be._snap = None  # pyright: ignore[reportPrivateUsage]


def test_a_cut_step_prepared_again_after_an_undo_gets_a_new_card_id(tmp_path: Path) -> None:
    be = MemoryBackend.load(_board(tmp_path))
    asm = Assembler(be, clock=FastClock(3600.0))  # every safety stop cuts at once
    asm.propose(start="proposal", replace=False, ops=[WORK], expected=None, dry_run=False)
    card = asm.card()
    assert card["status"] == "ready" and card["time_capped"]
    start = be.placement
    _set(be, _nudged(be))  # a person moves a part: another card
    assert asm.card()["card_id"] != card["card_id"]
    _set(be, start)  # and undoes it: the same board, plan, step and holds
    # the step is prepared again on a less loaded machine: its search goes further
    asm.clock = FastClock(100.0)
    again = asm.card()
    assert again["step_id"] == card["step_id"] and again["state_hash"] == card["state_hash"]
    assert again["plan_hash"] == card["plan_hash"] and again["time_capped"]
    assert again["card_id"] != card["card_id"]  # another result: the chat shows a new card
    with pytest.raises(AssemblyError) as err:
        asm.answer(card["step_id"], "accept", source="person", expected_card=card["card_id"])
    assert err.value.code == "stale_state" and err.value.details == {"current_card": again["card_id"]}
    out = asm.answer(again["step_id"], "accept", source="person", expected_card=again["card_id"])
    assert out["result"] == "committed"


def test_a_cut_step_with_the_same_result_and_a_whole_step_keep_their_card_id(tmp_path: Path) -> None:
    be = MemoryBackend.load(_board(tmp_path))
    asm = Assembler(be, clock=FastClock(3600.0))
    asm.propose(start="proposal", replace=False, ops=[WORK], expected=None, dry_run=False)
    card = asm.card()
    start = be.placement
    _set(be, _nudged(be))
    asm.card()
    _set(be, start)
    assert asm.card()["card_id"] == card["card_id"]  # cut at the same point: the same result, the same card
    # a step no safety stop cut is reproducible: its id is the key's, before and after a change and its undo
    asm.clock = time.monotonic
    _set(be, _nudged(be))
    asm.card()
    _set(be, start)
    whole = asm.card()
    assert not whole["time_capped"]
    assert whole["card_id"] == card_id(prep_key(be.snapshot(), asm._load().plan, whole["step_id"]))  # pyright: ignore[reportOptionalMemberAccess, reportPrivateUsage]
    _set(be, _nudged(be))
    asm.card()
    _set(be, start)
    assert asm.card()["card_id"] == whole["card_id"]


def test_an_old_plan_with_the_30_s_stage_cap_does_not_cut_its_stages(tmp_path: Path) -> None:
    from copperlint.intent.assembly.params import OLD_STAGE_CAP_NOTE

    board = _board(tmp_path)
    split = {"stage_budget": 3000, "stage_time_cap_s": 30}  # what an old plan file carries, and no work group
    place = {"k": 3, "sites_max": 60, "settle_budget": 800}

    def first(extra: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        be = MemoryBackend.load(board)
        asm = Assembler(be, clock=FastClock(1.0))  # a second per clock read: 30 s is over within a stage
        ops = [{"op": "params", "params": {"split": split, "place": place, **extra}}]
        asm.propose(start="proposal", replace=False, ops=ops, expected=None, dry_run=False)
        return asm.card(), asm.summary(), (be.read_plan() or {})["params"]

    card, summary, params = first({})
    assert card["phase"] == "stage" and not card["time_capped"]  # read as the 3600 s safety stop
    assert summary["notes"] == [OLD_STAGE_CAP_NOTE]
    assert params["split"]["stage_time_cap_s"] == 30 and "work" not in params  # the file is not rewritten
    # 30 s on purpose (the work group written): it cuts the stage, as asked
    card, summary, params = first({"work": {}})
    assert card["phase"] == "stage" and card["time_capped"] and "notes" not in summary
    assert params["split"]["stage_time_cap_s"] == 30 and "work" in params
