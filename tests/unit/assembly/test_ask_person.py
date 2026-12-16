"""The ``ask_person`` breakpoint: the contract field (loading, inheritance, hashes, who sets it) and the run
stopping at the floor step of a flagged cluster."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from assembly_support import FAST_PARAMS, FIXTURES, stripped_text  # noqa: E402

from bench.assembly.memory import MemoryBackend  # noqa: E402
from copperlint import assembling  # noqa: E402
from copperlint.assembling import Assembler, AssemblyError  # noqa: E402
from copperlint.intent.assembly import edits, model  # noqa: E402

EXAMPLE = ROOT / "schemas" / "examples" / "assembly.example.yaml"
LEAF = "cl-45bfe24e81"
BLOCK = "blk-45bfe24e81"
SIBLING = "cl-45bfe24e81-1"


def make(tmp_path: Path) -> tuple[MemoryBackend, Assembler]:
    src = FIXTURES["i2c-moisture-sensor"]
    board = tmp_path / src.name
    board.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    be = MemoryBackend.load(board)
    be.actor = "human:ui"
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    return be, asm


def set_field(be: MemoryBackend, cid: str, field: str, value: Any, actor: str = "human:ui") -> None:
    doc = be.read_plan()
    assert doc is not None
    op = {"op": "set", "cluster": cid, "fields": {field: value}}
    out, res = edits.apply_ops(doc, [op], be.static, be.intent, actor)
    assert res[0]["ok"], res
    be.write_plan(out)


def plan_of(be: MemoryBackend) -> model.Plan:
    doc = be.read_plan()
    assert doc is not None
    return model.load_plan(doc, be.static, be.intent)


def test_absent_means_false_and_hashes_of_old_plans_are_unchanged(tmp_path: Path) -> None:
    be, _ = make(tmp_path)
    doc = be.read_plan()
    assert doc is not None
    assert all("ask_person" not in c for c in doc["clusters"])
    plan = plan_of(be)
    assert not any(plan.ask_person_of(c.id) for c in plan.clusters)
    ph, dh = model.plan_hash(doc), model.doc_hash(doc)
    # an explicit false is a value of its own: the doc hash sees it, the plan hash does not
    with_false = copy.deepcopy(doc)
    with_false["clusters"][0]["ask_person"] = False
    assert model.plan_hash(with_false) == ph
    assert model.doc_hash(with_false) != dh


def test_the_committed_example_plan_loads_and_hashes_the_same_with_the_field_absent() -> None:
    doc = model.loads(EXAMPLE.read_text(encoding="utf-8"))
    model.validate(doc)
    assert all("ask_person" not in c for c in doc["clusters"])
    flagged = copy.deepcopy(doc)
    flagged["clusters"][0]["ask_person"] = True
    model.validate(flagged)
    assert model.plan_hash(flagged) == model.plan_hash(doc)
    assert model.doc_hash(flagged) != model.doc_hash(doc)


def test_child_inherits_and_may_set_false_and_a_non_bool_is_refused(tmp_path: Path) -> None:
    be, _ = make(tmp_path)
    set_field(be, BLOCK, "ask_person", True)
    plan = plan_of(be)
    assert plan.ask_person_of(BLOCK) and plan.ask_person_of(LEAF) and plan.ask_person_of(SIBLING)
    set_field(be, SIBLING, "ask_person", False)
    plan = plan_of(be)
    assert plan.ask_person_of(LEAF) and not plan.ask_person_of(SIBLING)
    set_field(be, SIBLING, "ask_person", None)  # back to inheriting
    assert plan_of(be).ask_person_of(SIBLING)
    doc = be.read_plan()
    assert doc is not None
    out, res = edits.apply_ops(
        doc,
        [{"op": "set", "cluster": LEAF, "fields": {"ask_person": "yes"}}],
        be.static,
        be.intent,
        "human:ui",
    )
    assert not res[0]["ok"]
    bad = copy.deepcopy(doc)
    bad["clusters"][0]["ask_person"] = "yes"
    with pytest.raises(Exception, match="ask_person"):
        model.load_plan(bad, be.static, be.intent)


def test_it_is_in_the_doc_hash_not_the_plan_hash(tmp_path: Path) -> None:
    be, _ = make(tmp_path)
    before = be.read_plan()
    assert before is not None
    set_field(be, LEAF, "ask_person", True)
    after = be.read_plan()
    assert after is not None
    assert model.plan_hash(after) == model.plan_hash(before)
    assert model.doc_hash(after) != model.doc_hash(before)


def test_only_a_person_sets_it(tmp_path: Path) -> None:
    be, _ = make(tmp_path)
    set_field(be, LEAF, "ask_person", True, actor="human:ui")
    doc = be.read_plan()
    assert doc is not None
    assert next(c for c in doc["clusters"] if c["id"] == LEAF).get("origin") != "person"
    before = copy.deepcopy(doc)
    for actor in ("agent:t", "agent:chat-1"):
        out, res = edits.apply_ops(
            doc, [{"op": "set", "cluster": LEAF, "fields": {"ask_person": False}}],
            be.static, be.intent, actor,
        )  # fmt: skip
        assert not res[0]["ok"] and res[0]["error"]["code"] == "person_only"
        assert model.doc_hash(out) == model.doc_hash(before)
    assert doc == before


def test_auto_stops_at_the_floor_step_and_a_persons_answer_lets_it_go_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    be, asm = make(tmp_path)
    set_field(be, BLOCK, "ask_person", True)
    res = asm.auto(200)
    assert res["stopped"] == "needs_person"
    card = asm.card()
    assert card["phase"] == "floor" and card["needs_person"] is True
    assert card["step_id"].startswith("fl:")
    cid = card["cluster"]["id"]
    commits = be.commits
    # the policy decision after the stop is never asked: auto breaks first
    calls: list[str] = []
    real = assembling.policy.decide

    def spy(view: Any) -> Any:
        calls.append(sys._getframe(1).f_code.co_name)  # pyright: ignore[reportPrivateUsage]
        return real(view)

    monkeypatch.setattr(assembling.policy, "decide", spy)
    assert asm.auto(5)["steps"] == 0 and be.commits == commits
    assert "auto" not in calls  # the run never asks the policy what to answer on that card
    assert asm.needs_person() is True
    # a model or policy answer on that card is refused (the agent's 409)
    for source in ("model", "policy"):
        with pytest.raises(AssemblyError) as exc:
            asm.answer(card["step_id"], "skip", source=source)
        assert exc.value.code == "needs_person"
    monkeypatch.undo()
    if card["candidates"]:
        out = asm.answer(card["step_id"], "choose", index=0, source="person", login="ann")
    else:
        out = asm.answer(card["step_id"], "skip", source="person", login="ann")
    assert out["result"] in ("committed", "skipped", "rolled_back", "pending")
    # the cluster's later steps do not stop again, and the run goes on to the next flagged floor or the end
    nxt = asm.auto(200)
    if nxt["stopped"] == "needs_person":
        again = asm.card()
        assert again["phase"] == "floor" and again["cluster"]["id"] != cid
    plan = plan_of(be)
    assert plan.ask_person_of(cid)


def test_only_the_floor_step_stops(tmp_path: Path) -> None:
    be, asm = make(tmp_path)
    set_field(be, BLOCK, "ask_person", True)
    stops: list[str] = []
    others = 0
    for _ in range(80):
        card = asm.card()
        if card["status"] == "done":
            break
        if card.get("needs_person"):
            stops.append(card["phase"])
            asm.answer(card["step_id"], "skip", source="person")
            continue
        others += 1
        assert asm.auto(1)["steps"] == 1
    assert stops and set(stops) == {"floor"}
    assert others > 0  # the stage, compact, fill and refine steps were not stopped


def test_a_hand_group_adds_no_second_wait(tmp_path: Path) -> None:
    be, asm = make(tmp_path)
    set_field(be, LEAF, "placement", "person")
    set_field(be, LEAF, "ask_person", True)
    asm.auto(200)
    card = asm.card()
    assert card["phase"] == "hand" and card["needs_person"] is True
    asm.answer(card["step_id"], "skip", source="person")
    after = asm.auto(200)
    assert after["stopped"] in ("done", "needs_person")
    if after["stopped"] == "needs_person":
        assert asm.card()["cluster"]["id"] != LEAF  # the hand group's own floor never asks again


def test_read_rows_carry_the_effective_value(tmp_path: Path) -> None:
    be, asm = make(tmp_path)
    set_field(be, BLOCK, "ask_person", True)
    _, rows = asm.plan_rows()
    by = {r["id"]: r for r in rows}
    assert by[BLOCK].get("ask_person") is True and by[LEAF].get("ask_person") is True
    other = [r for r in rows if r["id"] not in (BLOCK, LEAF, SIBLING) and not r.get("parent") == BLOCK]
    assert all("ask_person" not in r for r in other)
    assert asm.cluster_view(LEAF)["cluster"].get("ask_person") is True


def test_a_plan_written_behind_the_run_is_seen_by_the_prepared_step(tmp_path: Path) -> None:
    be, asm = make(tmp_path)
    while asm.card()["phase"] != "floor":
        assert asm.auto(1)["steps"] == 1
    assert asm.card()["needs_person"] is False
    old_id = asm.card()["card_id"]
    set_field(be, BLOCK, "ask_person", True)  # written without clearing the prepared step
    card = asm.card()
    assert card["needs_person"] is True and card["card_id"] != old_id
    set_field(be, BLOCK, "ask_person", False)
    assert asm.card()["needs_person"] is False and asm.card()["card_id"] == old_id


def test_setting_it_does_not_make_the_group_a_persons_and_a_replace_keeps_it(tmp_path: Path) -> None:
    be, asm = make(tmp_path)
    set_field(be, LEAF, "ask_person", True)
    doc = be.read_plan()
    assert doc is not None
    c = next(c for c in doc["clusters"] if c["id"] == LEAF)
    assert c.get("origin") != "person" and c.get("edited_by") != "human:ui"
    _, res = edits.apply_ops(
        doc, [{"op": "set", "cluster": LEAF, "fields": {"note": "x"}}],
        be.static, be.intent, "agent:t", protect_person=True,
    )  # fmt: skip
    assert res[0]["ok"], res  # the planner may still edit the group
    _, res = edits.apply_ops(
        doc, [{"op": "set", "cluster": LEAF, "fields": {"ask_person": None}}],
        be.static, be.intent, "agent:t", protect_person=True,
    )  # fmt: skip
    assert res[0]["error"]["code"] == "person_only"
    be.actor = "agent:t"
    asm.propose(
        start="proposal", replace=True, ops=[FAST_PARAMS], expected=plan_of(be).plan_hash, dry_run=False
    )
    assert plan_of(be).ask_person_of(LEAF)  # a fresh proposal keeps the flag where the group survives


def test_rows_say_the_flag_is_ignored_under_a_hand_group(tmp_path: Path) -> None:
    be, asm = make(tmp_path)
    set_field(be, BLOCK, "ask_person", True)
    set_field(be, LEAF, "placement", "person")
    _, rows = asm.plan_rows()
    by = {r["id"]: r for r in rows}
    assert by[BLOCK].get("ask_person") is True and "ask_person" not in by[LEAF]
    assert "ask_person" not in asm.cluster_view(LEAF)["cluster"]
    plan = plan_of(be)
    assert plan.ask_person_of(LEAF) and not plan.ask_person_active(LEAF)


def test_tree_rows_carry_the_value_in_effect(tmp_path: Path) -> None:
    from copperlint.intent.assembly import tree

    be, _ = make(tmp_path)
    set_field(be, BLOCK, "ask_person", True)
    set_field(be, SIBLING, "ask_person", False)
    set_field(be, LEAF, "placement", "person_inside")
    doc = be.read_plan()
    assert doc is not None
    _, rows = tree.build_tree(doc, be.static, be.facts, held=frozenset(), locked=frozenset())
    by = {r["id"]: r for r in rows if r["t"] == "c"}
    assert by[BLOCK].get("ask_person") is True
    assert "ask_person" not in by[SIBLING] and "ask_person" not in by[LEAF]
