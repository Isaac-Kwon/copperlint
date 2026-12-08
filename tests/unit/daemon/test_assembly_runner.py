"""The assembly runner over real board sessions (a fake KiCad under them): one commit per step, the stale
checks, locks and holds, the plan file as the only thing written, and the hand-off between sessions."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from assembly_support import FAST_PARAMS, live_stripped, offline

from copperlint.assembling import Assembler, AssemblyError, Commit
from copperlint.daemon.assembly import SessionBackend
from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError
from copperlint.intent.assembly import model

BOARD = "i2c-moisture-sensor"
ACTOR = "agent:t"


def wait_job(s: BoardSession, job: str, timeout: float = 240.0) -> dict[str, Any]:
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        j = s.job(job)
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.1)
    raise AssertionError("job did not end")


def start(s: BoardSession) -> dict[str, Any]:
    out = s.propose_assembly({"start": "proposal", "ops": [FAST_PARAMS]}, ACTOR)
    assert out["written"]
    return out


@pytest.fixture
def live(tmp_path: Path) -> Iterator[tuple[BoardSession, Any, Path]]:
    s, backend, board = live_stripped(tmp_path, BOARD)
    try:
        yield s, backend, board
    finally:
        s.close()


def sizes(card: dict[str, Any]) -> int:
    return len(json.dumps(card, separators=(",", ":"), ensure_ascii=False))


def test_card_and_summary_fit_and_are_deterministic(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    start(s)
    a = s.get_assembly("card", None, None, ACTOR)
    assert a["status"] == "ready" and a["phase"] == "stage" and a["answers"] and a["default"] in a["answers"]
    assert sizes(a) <= 1500
    assert sizes(s.get_assembly("summary", None, None, ACTOR)) <= 1000
    s._assembly()._asm._prep = None  # pyright: ignore[reportPrivateUsage, reportOptionalMemberAccess]
    b = s.get_assembly("card", None, None, ACTOR)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_a_huge_card_is_shrunk_under_its_budget() -> None:
    card: dict[str, Any] = {
        "step_id": "fl:" + "c" * 40 + ":3",
        "phase": "floor",
        "cluster": {
            "id": "c" * 47,
            "label": "L" * 40,
            "kind": "power",
            "domain": "power",
            "parent": "p" * 47,
            "parts": 40,
            "members": [[f"C{i}", "100nF 10V X7R", "0402_metric"] for i in range(40)],
            "more": 0,
            "ext_nets": ["NET_" + "x" * 40 for _ in range(6)],
            "slack_mm": 1.0,
        },
        "local": {"hard": 0, "soft": 12.5, "by_rule": {f"RULE-{i}": 3 for i in range(3)}},
        "candidates": [
            {"i": i, "at_mm": [123.456, 98.765], "rot_deg": 90.0, "d": {"hard": 0, "soft": -1.5},
             "new_hard": 0, "out_of_slack": 2, "near": "U1"}
            for i in range(5)
        ],
        "note": "n" * 300,
        "held_members": [f"R{i}" for i in range(12)],
    }  # fmt: skip
    out = Assembler._shrink(Assembler.__new__(Assembler), card)  # pyright: ignore[reportPrivateUsage]
    assert sizes(out) <= 1500
    assert len(out["candidates"]) >= 3


def test_every_applied_step_is_one_commit_and_undo_restores(live: tuple[BoardSession, Any, Path]) -> None:
    s, backend, _p = live
    start(s)
    before = {p.uuid: (p.x, p.y, p.rot) for p in backend.footprints()}
    card = s.get_assembly("card", None, None, ACTOR)
    n0 = len(backend.commits)
    out = s.assembly_step({"answer": "accept", "step_id": card["step_id"]}, ACTOR)
    assert out["result"] == "committed" and out["moved"] > 0
    assert len(backend.commits) == n0 + 1
    assert out["txn"]["hard_after"] is not None and "copperlint: assemble stage" in backend.commits[-1]
    assert out["card"]["step_id"] != card["step_id"]
    backend.run_action("common.Interactive.undo")
    assert {p.uuid: (p.x, p.y, p.rot) for p in backend.footprints()} == before


class RollingBack(SessionBackend):
    """A backend whose gate rolls every step back."""

    def commit(self, poses: Any, label: str, release: Any, expected_state: str) -> Commit:  # noqa: ARG002
        return Commit(False, 3, 5, 0)


def test_a_rolled_back_step_leaves_the_status_and_counts_an_attempt(
    live: tuple[BoardSession, Any, Path],
) -> None:
    s, _b, _p = live
    start(s)
    svc = s._assembly()  # pyright: ignore[reportPrivateUsage]
    asm: Assembler = svc._engine(ACTOR)  # pyright: ignore[reportPrivateUsage]
    asm.backend = RollingBack(s, ACTOR, svc._store_for())  # pyright: ignore[reportPrivateUsage]
    card = asm.card()
    out = asm.answer(card["step_id"], "accept", source="policy")
    assert out["result"] == "rolled_back"
    assert out["card"]["step_id"] == card["step_id"].rsplit(":", 1)[0] + ":2"
    sm = asm.summary()
    assert sm["counts"]["staged"] == 0 and sm["last"][-1]["result"] == "rolled_back"


def test_stale_step_stale_state_and_open_transaction(live: tuple[BoardSession, Any, Path]) -> None:
    s, backend, _p = live
    start(s)
    card = s.get_assembly("card", None, None, ACTOR)
    with pytest.raises(ServiceError) as exc:
        s.assembly_step({"answer": "accept", "step_id": "st:old:1"}, ACTOR)
    assert exc.value.code == "stale_step" and exc.value.details == {"current_step_id": card["step_id"]}
    uuid = next(p.uuid for p in backend.footprints() if not p.locked)
    backend.user_edit(uuid, x=backend.pose(uuid).x + 3_000_000)
    import time

    time.sleep(0.5)
    with pytest.raises(ServiceError) as exc:
        s.assembly_step({"answer": "accept", "step_id": card["step_id"]}, ACTOR)
    assert exc.value.code == "stale_state" and exc.value.retryable
    card = s.get_assembly("card", None, None, ACTOR)
    s.begin("mine", ACTOR)
    with pytest.raises(ServiceError) as exc:
        s.assembly_step({"answer": "accept", "step_id": card["step_id"]}, ACTOR)
    assert exc.value.code == "transaction_open"


def test_propose_dry_run_stale_plan_failing_op_review_and_status_writes(
    live: tuple[BoardSession, Any, Path],
) -> None:
    s, _b, board = live
    plan = board.parent / "copperlint" / "assembly.yaml"
    dry = s.propose_assembly({"start": "proposal", "dry_run": True}, ACTOR)
    assert not dry["written"] and not plan.exists()
    first = start(s)
    h = first["plan_hash_after"]
    text = plan.read_text(encoding="utf-8")
    with pytest.raises(ServiceError) as exc:
        s.propose_assembly({"start": "proposal"}, ACTOR)
    assert exc.value.code == "plan_exists"
    with pytest.raises(ServiceError) as exc:
        s.propose_assembly(
            {"ops": [{"op": "params", "params": {"seed": 4}}], "expected_plan_hash": "sha256:" + "0" * 64},
            ACTOR,
        )
    assert exc.value.code == "stale_plan" and exc.value.details == {"current_plan_hash": h}
    with pytest.raises(ServiceError) as exc:
        s.propose_assembly({"ops": [{"op": "reset", "cluster": "nope"}]}, ACTOR)
    assert exc.value.code == "unknown_cluster"
    assert plan.read_text(encoding="utf-8") == text
    out = s.propose_assembly({"ops": [{"op": "review", "state": "skipped"}]}, ACTOR)
    assert out["review"] == {"state": "skipped", "by": ACTOR, "at": out["review"]["at"]}
    with pytest.raises(ServiceError) as exc:
        s.set_assembly_review("reviewed", "x", ACTOR)
    assert exc.value.code == "forbidden_review"
    rv = s.set_assembly_review("reviewed", "Ann", "human:ui")["review"]
    assert rv["state"] == "reviewed" and rv["by"] == "Ann" and rv["at"]
    # a status write by the runner keeps the plan hash
    h2 = s.get_assembly("summary", None, None, ACTOR)["plan_hash"]
    card = s.get_assembly("card", None, None, ACTOR)
    s.assembly_step({"answer": "skip", "step_id": card["step_id"]}, ACTOR)
    sm = s.get_assembly("summary", None, None, ACTOR)
    assert sm["plan_hash"] == h2 and sm["counts"]["skipped"] == 1 and sm["review"] == rv


def test_locked_seed_is_built_in_place_and_never_moves(live: tuple[BoardSession, Any, Path]) -> None:
    s, backend, _p = live
    start(s)
    card = s.get_assembly("card", None, None, ACTOR)
    cid = card["cluster"]["id"]
    seed_ref = next(r for r in s.get_assembly("plan", None, None, ACTOR)["clusters"] if r["id"] == cid)[
        "seed_ref"
    ]
    comp = next(c for c in s.components() if c["ref"] == seed_ref)
    s.lock([comp["id"]], "human:ui")
    uuid = next(p.uuid for p in backend.footprints() if p.ref == seed_ref)
    pose = backend.pose(uuid)
    card = s.get_assembly("card", None, None, ACTOR)
    if card["status"] == "preparing":  # the lock voids the prepared step; a slow machine takes over 2 s
        wait_job(s, card["job"])
        card = s.get_assembly("card", None, None, ACTOR)
    out = s.assembly_step({"answer": "accept", "step_id": card["step_id"]}, ACTOR)
    assert out["result"] == "committed"
    now = backend.pose(uuid)
    assert (now.x, now.y, now.rot) == (pose.x, pose.y, pose.rot)


def test_a_part_the_person_moved_is_listed_and_a_mostly_held_board_is_blocked(
    live: tuple[BoardSession, Any, Path],
) -> None:
    s, backend, _p = live
    start(s)
    card = s.get_assembly("card", None, None, ACTOR)
    s.assembly_step({"answer": "accept", "step_id": card["step_id"]}, ACTOR)
    body = s.get_assembly(
        "cluster",
        next(
            c["id"] for c in s.get_assembly("plan", None, None, ACTOR)["clusters"] if c["status"] == "staged"
        ),
        None,
        ACTOR,
    )["body"]
    key = sorted(body["rel"])[-1]
    ref = next(c["ref"] for c in s.components() if c["id"] == key)
    uuid = next(p.uuid for p in backend.footprints() if p.ref == ref)
    backend.user_edit(uuid, x=backend.pose(uuid).x + 5_000_000)
    import time

    time.sleep(0.5)
    nxt = s.get_assembly("card", None, None, ACTOR)
    assert ref in nxt.get("held_members", [])


def test_blocked_when_under_a_tenth_is_movable(tmp_path: Path) -> None:
    s, _backend, _p = live_stripped(tmp_path, BOARD)
    try:
        start(s)
        ids = [c["id"] for c in s.components()]
        s.lock(ids[:-2], "human:ui")
        card = s.get_assembly("card", None, None, ACTOR)
        assert card["status"] == "blocked" and card["blocked"] == "held" and card["answers"] == []
    finally:
        s.close()


def test_run_placer_scope_moves_only_the_scope_and_a_cluster_needs_a_plan(
    live: tuple[BoardSession, Any, Path],
) -> None:
    s, backend, _p = live
    with pytest.raises(ServiceError) as exc:
        s.run_placer("scratch", 1, ACTOR, scope={"cluster": "cl-x"})
    assert exc.value.code == "no_plan"
    refs = [c["ref"] for c in s.components() if not c["locked"]][:3]
    before = {p.ref: (p.x, p.y, p.rot) for p in backend.footprints()}
    job = wait_job(s, s.run_placer("scratch", 1, ACTOR, scope={"refs": refs}, slack="none"))
    assert job["status"] == "done", job
    after = {p.ref: (p.x, p.y, p.rot) for p in backend.footprints()}
    moved = {r for r in before if before[r] != after[r]}
    assert moved and moved <= set(refs)
    assert job["result"]["frozen"].get("out_of_scope", 0) > 0


def test_only_the_plan_file_is_written_and_a_second_session_finishes_the_run(tmp_path: Path) -> None:
    s, board = offline(tmp_path, BOARD)
    writes: list[str] = []
    real_open, real_replace = open, os.replace
    sha = hashlib.sha256(board.read_bytes()).hexdigest()

    def spy_open(file: Any, mode: str = "r", *a: Any, **k: Any) -> Any:
        if any(c in mode for c in "wax+"):
            writes.append(os.path.abspath(str(file)))
        return real_open(file, mode, *a, **k)

    def spy_replace(src: Any, dst: Any) -> Any:
        writes.append(os.path.abspath(str(dst)))
        return real_replace(src, dst)

    try:
        import builtins

        start(s)
        first = s.get_assembly("card", None, None, ACTOR)
        s.assembly_step({"answer": "skip", "step_id": first["step_id"]}, ACTOR)
    finally:
        s.close()
    s2, _ = offline(tmp_path, BOARD)  # a fresh session over the same files: the plan is all it knows
    try:
        builtins_open = builtins.open
        builtins.open = spy_open  # type: ignore[assignment]
        os.replace = spy_replace  # type: ignore[assignment]
        try:
            res = s2.assembly_step({"answer": "auto", "max_steps": 200, "wait_s": 0}, ACTOR)
            assert res["result"] == "running"
            job = wait_job(s2, res["job"])
        finally:
            builtins.open = builtins_open
            os.replace = real_replace
        assert job["status"] == "done" and job["result"]["stopped"] == "done", job
        sm = s2.get_assembly("summary", None, None, ACTOR)
        assert sm["current"] is None and sm["counts"]["todo"] == 0
    finally:
        s2.close()
    assert hashlib.sha256(board.read_bytes()).hexdigest() == sha
    inside = [w for w in writes if os.sep + "copperlint" + os.sep in w or w.endswith(".jsonl")]
    plan_dir = str(board.parent / "copperlint")
    stray = [
        w
        for w in writes
        if w not in inside and "__pycache__" not in w and not w.startswith(str(tmp_path / "data"))
    ]
    assert not stray, stray
    assert any(w.startswith(plan_dir) for w in writes)
    assert model.loads((board.parent / "copperlint" / "assembly.yaml").read_text(encoding="utf-8"))


def test_unknown_plan_errors_map_to_service_errors(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    with pytest.raises(ServiceError) as exc:
        s.get_assembly("summary", None, None, ACTOR)
    assert exc.value.code == "no_plan"
    assert s.get_assembly("card", None, None, ACTOR)["blocked"] == "no_plan"
    start(s)
    with pytest.raises(ServiceError) as exc:
        s.get_assembly("cluster", "nope", None, ACTOR)
    assert exc.value.code == "unknown_cluster"
    with pytest.raises(AssemblyError):
        s._assembly()._engine(ACTOR).set_review("reviewed", "x", False)  # pyright: ignore[reportPrivateUsage]


def _run_auto(s: BoardSession) -> dict[str, Any]:
    res = s.assembly_step({"answer": "auto", "max_steps": 60, "wait_s": 0}, ACTOR)
    return wait_job(s, res["job"]) if res.get("job") else res


def _placed_but_off_board(s: BoardSession) -> list[str]:
    """Parts below a placed cluster that sit outside the board outline (the runner's staging area)."""
    svc = s._assembly()  # pyright: ignore[reportPrivateUsage]
    doc = svc._store_for().read() or {}  # pyright: ignore[reportPrivateUsage]
    snap = svc._engine(ACTOR).backend.snapshot()  # pyright: ignore[reportPrivateUsage]
    pts = snap.placement.outline.outer.pts
    x0, x1, y0, y1 = int(pts[:, 0].min()), int(pts[:, 0].max()), int(pts[:, 1].min()), int(pts[:, 1].max())
    by = {c["id"]: c for c in doc.get("clusters") or []}
    out: list[str] = []
    for c in by.values():
        up: Any = c
        while up is not None and up.get("status") != "placed":
            up = by.get(up.get("parent"))
        if up is None:
            continue
        for m in c["members"]:
            r = snap.static.index[m["id"]]
            if not (x0 <= snap.placement.x[r] <= x1 and y0 <= snap.placement.y[r] <= y1):
                out.append(f"{m['ref']} under {up['id']}")
    return out


def test_a_placed_block_split_another_way_is_restaged_never_left_off_board(tmp_path: Path) -> None:
    s, _board = offline(tmp_path, BOARD)
    params = {**FAST_PARAMS["params"], "place": {**FAST_PARAMS["params"]["place"], "settle_budget": 1}}

    def block(*leaves: tuple[str, list[str]]) -> dict[str, Any]:
        kids = [{"id": i, "members": m} for i, m in leaves]
        return {"params": params, "groups": [{"id": "blk", "children": kids}]}

    spec = block(("l1", ["IC1", "C1"]), ("l2", ["R1", "R2"]))
    try:
        s.propose_assembly({"start": "planner", "plan": spec}, ACTOR)
        assert _run_auto(s)["status"] == "done"
        plan = s.get_assembly("plan", None, None, ACTOR)
        assert {c["id"]: c["status"] for c in plan["clusters"]} == {
            "blk": "placed",
            "l1": "placed",
            "l2": "placed",
        }
        svc = s._assembly()  # pyright: ignore[reportPrivateUsage]
        assert not (svc._store_for().read() or {}).get("progress", {}).get("held")  # pyright: ignore[reportPrivateUsage]
        split = block(("n1", ["IC1", "C1", "R1"]), ("n2", ["R2"]))
        doc_hash = s.get_assembly("summary", None, None, ACTOR)["doc_hash"]
        out = s.propose_assembly(
            {"start": "planner", "plan": split, "replace": True, "expected_doc_hash": doc_hash}, ACTOR
        )
        assert out["restarted"] == ["blk", "l1", "l2"]  # same parts, split another way: no placed body
        plan = s.get_assembly("plan", None, None, ACTOR)
        assert {c["id"]: c["status"] for c in plan["clusters"]} == {"blk": "todo", "n1": "todo", "n2": "todo"}
        assert _run_auto(s)["status"] == "done"
        assert _placed_but_off_board(s) == []  # never a placed ancestor over parts beside the outline
        doc = svc._store_for().read() or {}  # pyright: ignore[reportPrivateUsage]
        assert not doc.get("progress", {}).get("held")  # the runner's own moves are not a person's
    finally:
        s.close()
