"""The run at a hand group: it goes on with everything else, waits with a card nobody but a person answers,
and goes on after Done (HP-AC2, HP-AC15 engine side). A fast board: the I2C moisture sensor with every part
dropped beside the outline."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from assembly_support import FAST_PARAMS, FIXTURES, stripped_text  # noqa: E402

from bench.assembly.memory import MemoryBackend  # noqa: E402
from copperlint.assembling import Assembler, AssemblyError  # noqa: E402
from copperlint.intent.assembly import edits  # noqa: E402

LEAF = "cl-45bfe24e81"  # three parts (a clock) under the block blk-45bfe24e81
BLOCK = "blk-45bfe24e81"
SIBLING = "cl-45bfe24e81-1"
CONNECTOR = "cl-4c33ea10f5"


def make(tmp_path: Path, **placement: str | None) -> tuple[MemoryBackend, Assembler]:
    src = FIXTURES["i2c-moisture-sensor"]
    board = tmp_path / src.name
    board.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    be = MemoryBackend.load(board)
    be.actor = "human:ui"
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    for cid, value in placement.items():
        set_placement(be, cid, value)
    return be, asm


def set_placement(be: MemoryBackend, cid: str, value: str | None) -> None:
    doc = be.read_plan()
    assert doc is not None
    op = {"op": "set", "cluster": cid, "fields": {"placement": value}}
    out, res = edits.apply_ops(doc, [op], be.static, be.intent, "human:ui")
    assert res[0]["ok"], res
    be.write_plan(out)


def status(be: MemoryBackend) -> dict[str, str]:
    doc = be.read_plan()
    assert doc is not None
    return {c["id"]: c["status"] for c in doc["clusters"]}


def rows_of(be: MemoryBackend, cid: str) -> list[int]:
    doc = be.read_plan()
    assert doc is not None
    c = next(c for c in doc["clusters"] if c["id"] == cid)
    return [be.static.index[m["id"]] for m in c["members"]]


def pose(be: MemoryBackend, r: int) -> tuple[int, int, int]:
    pl = be.placement
    return int(pl.x[r]), int(pl.y[r]), int(pl.rot[r])


def test_the_run_goes_on_and_stops_at_a_card_only_a_person_answers(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person"})
    mine = rows_of(be, LEAF)
    start = [pose(be, r) for r in mine]
    res = asm.auto(200)
    assert res["stopped"] == "needs_person"
    st = status(be)
    # everything that does not need the group is placed; its block waits for it
    assert (
        st[CONNECTOR] == "placed" and st[SIBLING] == "staged" and st[BLOCK] == "todo" and st[LEAF] == "todo"
    )
    doc = be.read_plan()
    assert doc is not None and doc["progress"].get("refine") is None and doc["progress"].get("fill") is None
    assert [pose(be, r) for r in mine] == start  # the run never touched the group's parts
    card = asm.card()
    assert card["phase"] == "hand" and card["step_id"].startswith(f"ha:{LEAF}:")
    assert card["needs_person"] is True and card["default"] is None
    assert card["answers"] == ["let_ai", "skip"] and card["hand"]["open"] == [LEAF]
    assert card["hand"]["placement"] == "person" and card["cluster"]["id"] == LEAF
    # no model, policy or chat answer takes it; nothing is written
    plan, commits = be.read_plan(), be.commits
    for source in ("model", "policy"):
        for answer in ("skip", "let_ai"):
            with pytest.raises(AssemblyError) as exc:
                asm.answer(card["step_id"], answer, source=source)
            assert exc.value.code == "needs_person"
    assert asm.needs_person() is True
    assert asm.auto(5)["steps"] == 0
    assert be.read_plan() == plan and be.commits == commits
    # the other cards tell a chat what waits (here: none left, so only the hand card is open)
    assert asm.summary()["hand"] == {"groups": 1, "open": [LEAF], "done": 0}


def test_other_cards_name_the_open_hand_groups(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person"})
    card = asm.card()
    assert card["phase"] != "hand" and card["hand_open"] == [LEAF]
    assert card["cluster"]["id"] != LEAF


def test_let_ai_hands_the_group_back_and_the_run_finishes(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person"})
    asm.auto(200)
    card = asm.card()
    out = asm.answer(card["step_id"], "let_ai", source="person", login="ann")
    assert out["result"] == "edited"
    doc = be.read_plan()
    assert doc is not None
    c = next(c for c in doc["clusters"] if c["id"] == LEAF)
    assert "placement" not in c and c["edited_by"] == "human:ui"  # a plan edit by the window's actor
    assert asm.card()["phase"] == "stage" and asm.card()["cluster"]["id"] == LEAF
    assert asm.auto(200)["stopped"] == "done"
    assert status(be)[LEAF] == "placed"


def test_skip_answers_the_hand_card_as_any_skip(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person"})
    asm.auto(200)
    out = asm.answer(asm.card()["step_id"], "skip", source="person")
    assert out["result"] == "skipped" and status(be)[LEAF] == "skipped"
    assert asm.auto(200)["stopped"] == "done"  # fill and refine come after it


def _put_on_board(be: MemoryBackend, rows: list[int], same_spot: bool = False) -> None:
    from copperlint.solver.place.geom import outline_box

    x0, y0, x1, y1 = outline_box(be.placement.outline)
    pl = be.placement
    x, y = pl.x.copy(), pl.y.copy()
    for k, r in enumerate(rows):
        x[r] = (x0 + x1) // 2
        y[r] = (y0 + y1) // 2 + (0 if same_spot else k * 9_000_000)
    be.placement = type(pl)(x, y, pl.rot, pl.side, pl.locked, pl.outline)
    be._snap = None  # pyright: ignore[reportPrivateUsage]


def test_done_person_needs_the_parts_on_the_board_and_no_new_hard_unless_anyway(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person"})
    asm.auto(200)
    mine = rows_of(be, LEAF)
    with pytest.raises(AssemblyError) as exc:  # the parts still lie beside the board
        asm.hand_done(LEAF)
    assert exc.value.code == "hand_incomplete" and exc.value.details is not None
    assert len(exc.value.details["refs"]) == len(mine)
    _put_on_board(be, mine, same_spot=True)
    with pytest.raises(AssemblyError) as exc:
        asm.hand_done(LEAF)
    assert exc.value.code == "hand_hard" and exc.value.details is not None
    found = exc.value.details["findings"]
    assert found and all(set(f) == {"id", "rule", "refs"} for f in found) and len(found) <= 20
    assert status(be)[LEAF] == "todo"  # a refusal writes nothing
    with pytest.raises(AssemblyError) as exc:
        asm.hand_done(LEAF, expected_state_hash="x" * 16)
    assert exc.value.code == "stale_state"
    before = [pose(be, r) for r in mine]
    edited_before = next(c for c in (be.read_plan() or {})["clusters"] if c["id"] == LEAF)["edited_by"]
    out = asm.hand_done(LEAF, anyway=True, login="ann")
    assert out["done"] and out["status"] == "placed" and out["hard"] > 0
    assert sorted(out["hold"]) == sorted(be.static.footprints[r].key for r in mine) and out["release"] == []
    doc = be.read_plan()
    assert doc is not None
    assert next(c for c in doc["clusters"] if c["id"] == LEAF)["status"] == "placed"
    assert doc["progress"]["bodies"][LEAF]["hand"] == "person"
    rec = doc["progress"]["hand"][LEAF]
    assert rec["state"] == "done" and rec["login"] == "ann" and rec["hard"] == out["hard"]
    entry = doc["progress"]["log"][-1]
    assert entry["answer"] == "done_anyway" and entry["placed_by"] == "person" and entry["result"] == "done"
    assert [pose(be, r) for r in mine] == before  # Done changes nothing on the board
    # a run event, not a plan edit: edited_by stays what the placement edit made it
    assert next(c for c in doc["clusters"] if c["id"] == LEAF)["edited_by"] == edited_before
    # the run goes on to the end and leaves the person's parts where they put them
    assert asm.auto(200)["stopped"] == "done"
    assert [pose(be, r) for r in mine] == before
    assert asm.summary()["hand"] == {"groups": 1, "open": [], "done": 1}
    with pytest.raises(AssemblyError) as exc:
        asm.hand_done(LEAF)
    assert exc.value.code == "hand_scope"


def test_reopen_take_over_and_back_to_the_ai(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person"})
    asm.auto(200)
    _put_on_board(be, rows_of(be, LEAF))
    asm.hand_done(LEAF, anyway=True)
    # Reopen: todo again, the body goes, the group counts as started
    out = asm.hand_state(LEAF, "open")
    assert out["status"] == "todo"
    doc = be.read_plan()
    assert doc is not None and LEAF not in doc["progress"]["bodies"]
    assert doc["progress"]["hand"][LEAF]["state"] == "started"
    assert asm.card()["phase"] == "hand" and asm.card()["hand"]["state"] == "started"
    # Take over an ai cluster: placement person, todo; inside a hand group it is refused
    out = asm.hand_state(CONNECTOR, "open")
    doc = be.read_plan()
    assert doc is not None
    assert next(c for c in doc["clusters"] if c["id"] == CONNECTOR)["placement"] == "person"
    assert status(be)[CONNECTOR] == "todo"
    # inside a hand group nothing can be taken over or handed back on its own: open its hand root instead
    set_placement(be, BLOCK, "person")
    for to in ("open", "ai"):
        with pytest.raises(AssemblyError) as exc:
            asm.hand_state(SIBLING, to)
        assert exc.value.code == "hand_scope"
    set_placement(be, BLOCK, None)
    # back to the AI: the explicit key goes and the run picks the group up on the next card
    asm.hand_state(LEAF, "ai")
    asm.hand_state(CONNECTOR, "ai")
    doc = be.read_plan()
    assert doc is not None and all(
        "placement" not in c for c in doc["clusters"] if c["id"] in (LEAF, CONNECTOR)
    )
    assert status(be)[LEAF] == "todo" and asm.card()["phase"] == "stage"


def test_an_agent_cannot_restructure_a_group_a_person_places(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{BLOCK: "person"})
    set_placement(be, SIBLING, "ai")  # an ai child inside the hand group is staged by the run
    be.actor = "agent:t"
    card = asm.card()
    assert card["phase"] == "stage" and card["cluster"]["id"] in {LEAF, SIBLING, "cl-45bfe24e81-2"} - {
        LEAF,
        "cl-45bfe24e81-2",
    }
    for answer, into in (("split", None), ("merge_into", LEAF)):
        with pytest.raises(AssemblyError) as exc:
            asm.answer(card["step_id"], answer, into=into, source="model")
        assert exc.value.code == "hand_group"


def test_done_waits_for_the_ai_groups_inside_it(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{BLOCK: "person"})
    set_placement(be, SIBLING, "ai")  # an ai child inside the hand group, still todo
    with pytest.raises(AssemblyError) as exc:
        asm.hand_done(BLOCK, anyway=True)
    assert exc.value.code == "hand_scope" and status(be)[BLOCK] == "todo"
