"""Hand placement over a real board session (a fake KiCad under it): the scope guard, the write path with its
HARD gate, holds on Done, the agent guard, the placer, the reads and the offline audit."""

from __future__ import annotations

import hashlib
import json
import random
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import CODES, ServiceError
from copperlint.intent.assembly import hand

from .hand_support import AGENT, BLOCK, BOARD, LEAF, PERSON, draft, hand_session, members, state_hash


@pytest.fixture
def hs(tmp_path: Path) -> Iterator[BoardSession]:
    s, _be, _board = hand_session(tmp_path)
    try:
        yield s
    finally:
        s.close()


def keys_of(s: BoardSession) -> list[str]:
    return [m["key"] for m in members(s)]


def held_keys(s: BoardSession) -> set[str]:
    assert s._session is not None  # pyright: ignore[reportPrivateUsage]
    held = s._session.held()  # pyright: ignore[reportPrivateUsage]
    return {fp.key for fp in s._static.footprints if fp.fp_uuid in held}  # pyright: ignore[reportPrivateUsage]


def raises(code: str, fn: Any, *a: Any, **kw: Any) -> ServiceError:
    with pytest.raises(ServiceError) as ei:
        fn(*a, **kw)
    assert ei.value.code == code
    assert ei.value.http_status == CODES[code][1]
    return ei.value


def poses(s: BoardSession) -> dict[str, tuple[int, int, int]]:
    snap = s.assembly_snapshot()
    pl = snap.placement
    return {
        fp.key: (int(pl.x[i]), int(pl.y[i]), int(pl.rot[i])) for i, fp in enumerate(snap.static.footprints)
    }


# ---- AC3, AC4: the codes and the scope guard -------------------------------------------------------


def test_scope_guard_refuses_a_bad_draft_before_anything_runs(hs: BoardSession) -> None:
    keys = keys_of(hs)
    good = draft(hs, keys)
    h = state_hash(hs)
    before = poses(hs)
    bad: list[list[dict[str, Any]]] = [
        [{"tool": "pack_and_lock_group", "args": good[0]["args"]}],
        [{"tool": "move_to", "args": {"ref": "C1", "x_mm": 1, "y_mm": 1, "rot_deg": 0}}],
        [good[0], good[0]],
        good[::-1],
        good * 150,
        [],
    ]
    for actions in bad:
        for call in (hs.hand_preview, hs.hand_apply):
            raises("invalid_arguments", call, LEAF, actions, h, PERSON)
    other = next(fp.key for fp in hs._static.footprints if fp.key not in keys)  # pyright: ignore[reportPrivateUsage]
    out = [{"tool": "move_to", "args": {"id": other, "x_mm": 1, "y_mm": 1, "rot_deg": 0}}]
    err = raises("hand_scope", hs.hand_apply, LEAF, out, h, PERSON)
    assert err.details is not None and err.details["refs"] == [other]
    raises("hand_scope", hs.hand_apply, BLOCK, good, h, PERSON)  # an AI cluster
    raises("unknown_cluster", hs.hand_apply, "nope", good, h, PERSON)
    assert poses(hs) == before


def test_check_actions_refuses_locked_members(hs: BoardSession) -> None:
    plan, members_, _locked, _held = hs._assembly()._reader(PERSON)[0].hand_scope(LEAF)  # pyright: ignore[reportPrivateUsage]
    keys = sorted(members_)
    acts = [{"tool": "move_to", "args": {"id": k, "x_mm": 1, "y_mm": 1, "rot_deg": 0}} for k in keys]
    found = hand.check_actions(plan, LEAF, acts, member_keys=members_, locked={keys[1]: "anchor"})
    assert [(p.code, p.refs) for p in found] == [("locked", (keys[1],))]
    assert hand.check_actions(plan, LEAF, acts, member_keys=members_, locked={}) == []


def test_the_error_codes_are_in_the_table() -> None:
    for code, status in (
        ("needs_person", 409), ("person_only", 403), ("hand_group", 409), ("hand_scope", 409),
        ("hand_incomplete", 409), ("hand_hard", 409), ("would_raise_hard", 409),
    ):  # fmt: skip
        assert CODES[code][1] == status


def test_each_code_comes_from_one_request(hs: BoardSession) -> None:
    keys = keys_of(hs)
    good = draft(hs, keys)
    h = state_hash(hs)
    raises("person_only", hs.hand_done, {"cluster": LEAF}, AGENT)
    raises("person_only", hs.hand_apply, LEAF, good, h, AGENT)
    raises("hand_group", hs.apply, [{"tool": "move_to", "args": good[0]["args"]}], None, None, True, AGENT)
    raises("hand_incomplete", hs.hand_done, {"cluster": LEAF}, PERSON)  # every part is off the board
    raises("hand_scope", hs.hand_done, {"cluster": BLOCK}, PERSON)
    # agents never set a placement
    ops = [{"op": "set", "cluster": BLOCK, "fields": {"placement": "person"}}]
    raises("person_only", hs.propose_assembly, {"ops": ops}, AGENT)
    # a part on the board whose body crosses the edge leaves a HARD finding (Done then needs "anyway")
    edge = [{"tool": "move_to", "args": {**a["args"]}} for a in good]
    edge[0]["args"]["x_mm"] = 87.0
    hs.hand_apply(LEAF, edge, h, PERSON)
    ks = sorted(keys)
    pile = [{"tool": "move_to", "args": {"id": k, "x_mm": 600, "y_mm": 600, "rot_deg": 0}} for k in ks]
    n = len(hs._session.checkpoints)  # pyright: ignore[reportPrivateUsage, reportOptionalMemberAccess]
    err = raises("would_raise_hard", hs.hand_apply, LEAF, pile, state_hash(hs), PERSON)
    assert err.details is not None and set(err.details) >= {"hard_before", "hard_after", "new_hard"}
    assert err.details["hard_after"] > err.details["hard_before"]
    assert len(hs._session.checkpoints) == n  # pyright: ignore[reportPrivateUsage, reportOptionalMemberAccess]
    err = raises("hand_hard", hs.hand_done, {"cluster": LEAF}, PERSON)
    assert err.details is not None and 0 < len(err.details["findings"]) <= 20


# ---- AC5: property ---------------------------------------------------------------------------------


def test_random_drafts_move_only_members_and_hold_them(tmp_path: Path) -> None:
    s, _be, _board = hand_session(tmp_path)
    try:
        rng = random.Random(7)
        keys = sorted(keys_of(s))
        others = sorted(fp.key for fp in s._static.footprints if fp.key not in keys)  # pyright: ignore[reportPrivateUsage]
        applies = 0
        for i in range(4):
            pick = sorted(rng.sample(keys, rng.randint(1, len(keys))))
            acts = draft(s, pick, dx_mm=rng.uniform(-3, 3))
            if i % 2:  # a non-member key in the draft: the whole draft is refused, nothing moves
                extra = sorted([*pick, rng.choice(others)])
                bad = [
                    {"tool": "move_to", "args": {"id": k, "x_mm": 50, "y_mm": 50, "rot_deg": 0}}
                    for k in extra
                ]
                before = poses(s)
                raises("hand_scope", s.hand_apply, LEAF, bad, state_hash(s), PERSON)
                assert poses(s) == before
                continue
            before = poses(s)
            out = s.hand_apply(LEAF, acts, state_hash(s), PERSON)
            if not out["applied"]:
                continue
            applies += 1
            after = poses(s)
            moved = {k for k in after if after[k] != before[k]}
            assert moved <= set(keys)
            assert moved <= held_keys(s)
            assert out["hand"]["applies"] == applies and out["hand"]["state"] == "started"
        doc = s._assembly().plan_doc()  # pyright: ignore[reportPrivateUsage]
        assert doc is not None and doc["progress"]["hand"][LEAF]["applies"] == applies >= 1
    finally:
        s.close()


# ---- AC6: the write path --------------------------------------------------------------------------


def test_apply_is_one_undo_entry_and_a_changed_board_is_stale(hs: BoardSession) -> None:
    keys = keys_of(hs)
    acts = draft(hs, keys)
    h = state_hash(hs)
    raises("stale_state", hs.hand_apply, LEAF, acts, "sha256:" + "0" * 64, PERSON)
    pv = hs.hand_preview(LEAF, acts, h, PERSON)
    assert set(pv) >= {"local", "findings", "resolved", "would_raise_hard"}
    assert not any(r["legalised"] for r in pv["resolved"])  # no auto legalise
    out = hs.hand_apply(LEAF, acts, h, PERSON, "abc12345")
    assert out["applied"] and out["txn_state"] == "committed" and sorted(out["held"]) == ["C1", "IC1", "X1"]
    assert out["txn"]["steps"] == 1 and out["txn"]["state"] == "committed"  # one step, one undo entry
    assert held_keys(hs) >= set(keys)


# ---- AC7: holds on Done ---------------------------------------------------------------------------


def test_done_person_holds_and_stale_done_changes_nothing(hs: BoardSession) -> None:
    keys = keys_of(hs)
    hs.hand_apply(LEAF, draft(hs, keys), state_hash(hs), PERSON)
    # take the holds away to see Done put them back
    hs.release_hold(keys)
    assert not held_keys(hs) & set(keys)
    plan = hs.get_assembly("hand", None, None, PERSON)["plan_hash"]
    raises(
        "stale_plan",
        hs.hand_done,
        {"cluster": LEAF, "anyway": True, "expected_plan_hash": "sha256:x"},
        PERSON,
    )
    raises(
        "stale_state",
        hs.hand_done,
        {"cluster": LEAF, "anyway": True, "expected_state_hash": "sha256:x"},
        PERSON,
    )
    assert not held_keys(hs) & set(keys)
    logged: list[str] = []
    log = hs._log  # pyright: ignore[reportPrivateUsage]
    assert log is not None
    orig = log.append
    log.append = lambda kind, **kw: (logged.append(kind), orig(kind, **kw))[1]  # type: ignore[method-assign]
    out = hs.hand_done(
        {"cluster": LEAF, "anyway": True, "expected_plan_hash": plan, "expected_state_hash": state_hash(hs)},
        PERSON,
    )
    assert out["done"] and out["placement"] == "person" and sorted(out["hold"]) == sorted(keys)
    assert set(keys) <= held_keys(hs) and "hand_held" in logged


def test_done_person_inside_releases_the_holds(tmp_path: Path) -> None:
    s, _be, _board = hand_session(tmp_path, "person_inside")
    try:
        keys = keys_of(s)
        s.hand_apply(LEAF, draft(s, keys), state_hash(s), PERSON)
        assert set(keys) <= held_keys(s)
        logged: list[str] = []
        log = s._log  # pyright: ignore[reportPrivateUsage]
        assert log is not None
        orig = log.append
        log.append = lambda kind, **kw: (logged.append(kind), orig(kind, **kw))[1]  # type: ignore[method-assign]
        out = s.hand_done({"cluster": LEAF, "anyway": True}, PERSON)
        assert out["placement"] == "person_inside" and sorted(out["release"]) == sorted(keys)
        assert sorted(out["released"]) == ["C1", "IC1", "X1"]
        assert not held_keys(s) & set(keys) and "hand_released" in logged
    finally:
        s.close()


# ---- AC8: agents and the placer -------------------------------------------------------------------


def test_agents_cannot_move_hand_parts(hs: BoardSession) -> None:
    keys = keys_of(hs)
    acts = [{"tool": "move_to", "args": {**draft(hs, keys)[0]["args"]}}]
    h = state_hash(hs)
    raises("hand_group", hs.apply, acts, None, h, True, AGENT)
    pv = hs.preview(acts, h, True, AGENT)
    assert pv["refused"]["code"] == "hand_group" and pv["refused"]["refs"]
    assert hs.preview(acts, h, True)["refused"] is None  # a person's preview is not an agent's


def test_the_placer_leaves_hand_parts_in_place(hs: BoardSession) -> None:
    keys = set(keys_of(hs))
    before = {k: v for k, v in poses(hs).items() if k in keys}
    job = hs.run_placer("improve", 1, AGENT, time_cap_s=5.0)
    end = time.monotonic() + 240
    while hs.job(job)["status"] in ("queued", "running") and time.monotonic() < end:
        time.sleep(0.1)
    assert hs.job(job)["status"] == "done"
    assert {k: v for k, v in poses(hs).items() if k in keys} == before


# ---- AC9: the read --------------------------------------------------------------------------------


def test_hand_read_is_ordered_repeatable_and_agrees_between_window_and_mcp(hs: BoardSession) -> None:
    a = hs.get_assembly("hand", LEAF, None, PERSON)
    b = hs.get_assembly("hand", LEAF, None, PERSON)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    ms = [r for r in a["rows"] if r["t"] == "m"]
    assert [m["ref"] for m in ms] == ["C1", "IC1", "X1"]
    nets = [r for r in a["rows"] if r["t"] == "n"]
    assert nets == sorted(nets, key=lambda n: n["net"])
    assert any(n.get("rail") for n in nets)
    for n in nets:
        if n.get("rail"):
            assert "inner" not in n and "ext" not in n
        else:
            assert "inner" in n and "ext" in n
    mcp = hs.get_assembly("hand", LEAF, None, AGENT, compact=True)
    assert len(json.dumps(mcp, separators=(",", ":"))) <= 6000
    assert [r["ref"] for r in mcp["rows"] if r["t"] == "m"] == [m["ref"] for m in ms]
    assert all("inner" not in r for r in mcp["rows"])
    idx = hs.get_assembly("hand", None, None, PERSON)
    assert idx["open"] == [LEAF] and idx["waiting"] is True
    assert [r["id"] for r in idx["rows"]][:2] == [BLOCK, LEAF]
    assert hs.get_assembly("hand", None, None, AGENT, compact=True)["rows"] == idx["rows"]


# ---- AC10: suggest --------------------------------------------------------------------------------


def test_suggest_is_a_deterministic_preview_job(hs: BoardSession) -> None:
    def run() -> Any:
        job = hs.hand_suggest(LEAF, "arrange", 3, False, state_hash(hs), PERSON)
        end = time.monotonic() + 240
        while hs.job(job)["status"] in ("queued", "running") and time.monotonic() < end:
            time.sleep(0.1)
        j = hs.job(job)
        assert j["status"] == "done", j
        return json.dumps(j.get("result"), sort_keys=True, default=str)

    assert run() == run()
    raises("person_only", hs.hand_suggest, LEAF, "arrange", 3, False, None, AGENT)
    raises("hand_scope", hs.hand_suggest, BLOCK, "arrange", 3, False, None, PERSON)
    cancelled = hs.cancel_job(hs.hand_suggest(LEAF, "tidy", 1, False, None, PERSON))
    assert cancelled["status"] in ("cancelled", "done", "running", "queued")


# ---- AC11: an offline session never writes the user's board ----------------------------------------


def test_offline_hand_flow_leaves_the_board_file_alone(tmp_path: Path) -> None:
    from assembly_support import FAST_PARAMS, offline

    s, board = offline(tmp_path, BOARD)
    try:
        digest = hashlib.sha256(board.read_bytes()).hexdigest()
        assert s.propose_assembly({"start": "proposal", "ops": [FAST_PARAMS]}, AGENT)["written"]
        ops = [{"op": "set", "cluster": LEAF, "fields": {"placement": "person"}}]
        assert s.propose_assembly({"ops": ops}, PERSON)["written"]
        keys = keys_of(s)
        assert s.hand_apply(LEAF, draft(s, keys), state_hash(s), PERSON)["applied"]
        assert s.hand_done({"cluster": LEAF, "anyway": True}, PERSON)["done"]
        assert hashlib.sha256(board.read_bytes()).hexdigest() == digest
    finally:
        s.close()


# ---- AC8 (patterns) and agents answering a hand card ------------------------------------------------


def test_apply_pattern_treats_hand_parts_like_held_parts(
    hs: BoardSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from copperlint.solver import actions as act
    from copperlint.solver.patterns import base

    seen: list[dict[int, str]] = []

    def fake(static: Any, p: Any, intent: Any, entry: Any, frozen: Any, opts: Any) -> Any:
        seen.append(dict(frozen))
        return base.Proposal("e", "array", (), (), ())

    monkeypatch.setattr(base, "require_applicable", lambda *a, **k: None)
    monkeypatch.setattr(base, "generate", fake)
    monkeypatch.setattr(base, "screen", lambda ev, found, conflict: found)
    keys = set(keys_of(hs))
    ev = hs._evaluator_now().fork()  # pyright: ignore[reportPrivateUsage]
    call = [{"tool": "apply_pattern", "args": {"entry": "e"}}]
    act.resolve_actions(ev, call, auto_legalise=False, fixed=keys)
    rows = {hs._static.index[k] for k in keys}  # pyright: ignore[reportPrivateUsage]
    assert rows <= set(seen[0]) and all(seen[0][r] == "held" for r in rows)
    act.resolve_actions(hs._evaluator_now().fork(), call, auto_legalise=False)  # pyright: ignore[reportPrivateUsage]
    assert not rows & set(seen[1])


def test_an_agent_cannot_skip_a_hand_card(hs: BoardSession) -> None:
    def wait(job: str) -> None:
        end = time.monotonic() + 240
        while hs.job(job)["status"] in ("queued", "running") and time.monotonic() < end:
            time.sleep(0.2)

    res = hs.assembly_step({"answer": "auto", "max_steps": 50}, AGENT, "model")
    if res.get("job"):
        wait(res["job"])
    card = hs.get_assembly("card", None, None, AGENT)
    while card.get("status") == "preparing":
        wait(card["job"])
        card = hs.get_assembly("card", None, None, AGENT)
    assert str(card.get("step_id", "")).startswith("ha:"), {
        k: card.get(k) for k in ("status", "blocked", "job")
    }
    args = {"answer": "skip", "step_id": card["step_id"], "expected_card": card.get("card_id")}
    raises("needs_person", hs.assembly_step, args, AGENT, "model")
    assert hs.get_assembly("card", None, None, AGENT)["step_id"] == card["step_id"]


# ---- review fixes: busy KiCad, fail-closed guard, Done rollback, stale suggestion -------------------


def test_a_busy_kicad_refuses_a_hand_apply_instead_of_queueing_it(hs: BoardSession) -> None:
    acts = draft(hs, keys_of(hs))
    h = state_hash(hs)

    def busy(*_a: Any, **_k: Any) -> Any:
        raise ServiceError("kicad_busy", "busy")

    hs._apply = busy  # type: ignore[method-assign]  # pyright: ignore[reportPrivateUsage]
    raises("kicad_busy", hs.hand_apply, LEAF, acts, h, PERSON)
    assert not hs._queued  # pyright: ignore[reportPrivateUsage]


def test_an_unreadable_plan_refuses_an_agent_instead_of_freeing_hand_parts(hs: BoardSession) -> None:
    acts = [{"tool": "move_to", "args": {**draft(hs, keys_of(hs))[0]["args"]}}]
    h = state_hash(hs)

    def broken() -> Any:
        raise ServiceError("invalid_plan", "the plan does not load")

    hs._assembly().hand_fixed_keys = broken  # type: ignore[method-assign]  # pyright: ignore[reportPrivateUsage]
    raises("invalid_plan", hs.apply, acts, None, h, True, AGENT)
    raises("invalid_plan", hs.run_placer, "improve", 1, AGENT)
    assert hs._hand_fixed_for(PERSON) == frozenset()  # pyright: ignore[reportPrivateUsage]


def test_done_reopens_the_group_when_the_holds_cannot_be_set(hs: BoardSession) -> None:
    keys = keys_of(hs)
    hs.hand_apply(LEAF, draft(hs, keys), state_hash(hs), PERSON)
    hs.release_hold(keys)

    log = hs._log  # pyright: ignore[reportPrivateUsage]
    assert log is not None
    orig = log.append

    def fail_held(kind: str, **kw: Any) -> Any:
        if kind == "hand_held":
            raise ServiceError("kicad_busy", "busy")
        return orig(kind, **kw)

    log.append = fail_held  # type: ignore[method-assign]
    raises("kicad_busy", hs.hand_done, {"cluster": LEAF, "anyway": True}, PERSON)
    log.append = orig  # type: ignore[method-assign]
    row = next(r for r in hs.get_assembly("hand", None, None, PERSON)["rows"] if r["id"] == LEAF)
    assert row["state"] != "done"
    hs._assembly().hand_scope(LEAF, None)  # pyright: ignore[reportPrivateUsage]  # open again


def test_a_suggestion_cannot_be_applied_after_the_group_is_done(hs: BoardSession) -> None:
    job = hs.hand_suggest(LEAF, "arrange", 3, False, state_hash(hs), PERSON)
    end = time.monotonic() + 240
    while hs.job(job)["status"] in ("queued", "running") and time.monotonic() < end:
        time.sleep(0.1)
    assert hs.job(job)["status"] == "done"
    hs.hand_apply(LEAF, draft(hs, keys_of(hs)), state_hash(hs), PERSON)
    hs.hand_done({"cluster": LEAF, "anyway": True}, PERSON)
    raises("hand_scope", hs.apply_place_preview, job, state_hash(hs), PERSON)


# ---- the ask_person breakpoint over the session ------------------------------------------------------


def test_an_agent_cannot_set_ask_person_but_a_person_can(hs: BoardSession) -> None:
    ops = [{"op": "set", "cluster": BLOCK, "fields": {"ask_person": True}}]
    raises("person_only", hs.propose_assembly, {"ops": ops}, AGENT)
    assert hs.propose_assembly({"ops": ops}, PERSON)["written"]


def test_an_agent_answer_on_a_stopped_floor_step_is_a_409(tmp_path: Path) -> None:
    s, _be, _board = hand_session(tmp_path, placement=None)
    try:
        ops = [{"op": "set", "cluster": BLOCK, "fields": {"ask_person": True}}]
        assert s.propose_assembly({"ops": ops}, PERSON)["written"]
        res = s.assembly_step({"answer": "auto", "max_steps": 50}, AGENT, "model")
        end = time.monotonic() + 240
        job = res.get("job")
        while job and s.job(job)["status"] in ("queued", "running") and time.monotonic() < end:
            time.sleep(0.2)
        card = s.get_assembly("card", None, None, AGENT)
        wait_end = time.monotonic() + 240
        while card.get("status") == "preparing" and time.monotonic() < wait_end:
            time.sleep(0.2)
            card = s.get_assembly("card", None, None, AGENT)
        assert card.get("status") != "preparing", "the card was still preparing after 240 s"
        assert str(card.get("step_id", "")).startswith("fl:") and card["needs_person"] is True
        args = {"answer": "skip", "step_id": card["step_id"], "expected_card": card.get("card_id")}
        raises("needs_person", s.assembly_step, args, AGENT, "model")
        assert s.get_assembly("card", None, None, AGENT)["step_id"] == card["step_id"]
    finally:
        s.close()
