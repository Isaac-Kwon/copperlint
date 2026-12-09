"""Staged assembly on a board whose parts all start off the board (as after Update PCB), with one part the
person already put on the board: no step may be rolled back by the HARD gate, edge connectors are put on the
edge, and the run ends no worse than it started."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest
from assembly_support import FAST_PARAMS, FIXTURES, copper_freed, stripped_text

from copperlint.assembling import Assembler
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import apply_poses
from copperlint.solver.place.edge_tabs import off_edge_rows

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.assembly.memory import MemoryBackend  # noqa: E402


def _board(tmp_path: Path, name: str, keep_ref: str | None) -> Path:
    src = FIXTURES[name].read_text(encoding="utf-8")
    text = stripped_text(src)
    if keep_ref is not None:  # the person placed this one already: back where the original board has it
        rb = parse_board(src)
        ox, oy = rb.static.origin
        i = next(i for i, fp in enumerate(rb.static.footprints) if fp.ref == keep_ref)
        pl = rb.placement
        pose = (int(pl.x[i]) + ox, int(pl.y[i]) + oy, int(pl.rot[i]))
        text = apply_poses(text, {rb.static.footprints[i].fp_uuid: pose})
    out = tmp_path / FIXTURES[name].name
    out.write_text(text, encoding="utf-8", newline="")
    return out


ANCHOR = {"id": "a1", "status": "approved", "provenance": {"by": "human"}, "component": "J1", "edge": "W"}


@pytest.mark.parametrize(
    ("name", "keep", "anchors"),
    [("i2c-moisture-sensor", "IC1", []), ("hasp-switchplate", None, [ANCHOR])],
)
def test_no_step_rolls_back_and_the_run_ends_no_worse(
    tmp_path: Path, name: str, keep: str | None, anchors: list[dict[str, object]]
) -> None:
    be = MemoryBackend.load(_board(tmp_path, name, keep), intent={"anchors": anchors})
    start = be.snapshot()
    fps = start.static.footprints
    tabs = [i for i, fp in enumerate(fps) if fp.edge_tab is not None]
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    res = asm.auto(200)
    assert res["stopped"] == "done"
    log = (be.read_plan() or {})["progress"]["log"]
    assert not (be.read_plan() or {})["progress"].get("held")  # the runner's own moves are not a person's
    # no step is rolled back: staging never takes a part that sits on the board off it (that added a
    # HARD-OUTLINE finding), and floor, fill and refine count the routing-tier HARD rules (VIA-IN-PAD) the
    # gate's full lint counts
    assert not [e for e in log if e["result"] == "rolled_back"]
    assert res["rolled_back"] == 0
    end = be.snapshot()
    assert end.hard <= start.hard
    phases = [e["step_id"].split(":")[0] for e in (be.read_plan() or {})["progress"]["log"]]
    assert phases[-1] == "re" and ("an" in phases) == bool(tabs or anchors)
    if anchors:  # the anchored connector sits on the west edge, as the whole-board placer's stage 0 puts it
        rows = [r for r in range(len(fps)) if fps[r].ref == "J1"]
        assert not [v for v in be.report()["body"]["violations"] if v["rule"] == "HARD-ANCHOR"]
        assert int(end.placement.x[rows[0]]) < int(start.placement.x[rows[0]])
    poses = [(int(end.placement.x[i]), int(end.placement.y[i]), int(end.placement.rot[i]),
              int(end.placement.side[i])) for i in range(len(fps))]  # fmt: skip
    assert off_edge_rows(fps, end.placement.outline, poses) == []


def test_a_needs_person_step_takes_only_a_person_answer(tmp_path: Path) -> None:
    from copperlint.assembling import AssemblyError

    be = MemoryBackend.load(_board(tmp_path, "i2c-moisture-sensor", None))
    be.actor = "agent:t"
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    for _ in range(2):  # two failed model answers on one cluster
        asm.answer(asm.card()["step_id"], "retry", source="model")
    card = asm.card()
    assert card["needs_person"] is True
    plan_before, commits = be.read_plan(), be.commits
    for source in ("model", "policy"):
        with pytest.raises(AssemblyError) as exc:
            asm.answer(card["step_id"], card["default"], index=card.get("default_index"), source=source)
        assert exc.value.code == "needs_person"
    assert asm.auto(5)["stopped"] == "needs_person" and asm.auto(5)["steps"] == 0
    assert be.read_plan() == plan_before and be.commits == commits  # nothing written
    out = asm.answer(card["step_id"], "skip", source="person")
    assert out["result"] == "skipped" and not asm.card()["needs_person"]


def test_plan_rows_carry_label_local_and_attempts(tmp_path: Path) -> None:
    be = MemoryBackend.load(_board(tmp_path, "i2c-moisture-sensor", None))
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    first = asm.card()
    assert any(m[2] != "unknown" for m in first["cluster"]["members"])  # package class from the facts
    asm.auto(1)
    _, rows = asm.plan_rows()
    assert all(isinstance(r["label"], str) and isinstance(r["attempts"], int) for r in rows)
    done = next(r for r in rows if r["id"] == first["cluster"]["id"])
    if done["status"] == "staged":
        assert done["local"] == {"hard": 0, "soft": first["local"]["soft"]}


def test_a_halt_is_no_attempt_and_a_cancel_during_preparation_commits_nothing(tmp_path: Path) -> None:
    from copperlint.assembling import AssemblyHalted

    be = MemoryBackend.load(_board(tmp_path, "i2c-moisture-sensor", None))
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    real = be.commit

    def paused(*_a: object, **_k: object) -> object:
        raise AssemblyHalted("paused", "the session is paused")

    be.commit = paused  # type: ignore[method-assign]
    plan_before = be.read_plan()
    for _ in range(4):
        assert asm.auto(3)["stopped"] == "escalated"
    assert be.read_plan() == plan_before  # no attempt counted, nothing logged or saved
    be.commit = real  # type: ignore[method-assign]
    calls = iter([False, True])  # the cancel arrives while the step is prepared
    res = asm.auto(3, cancelled=lambda: next(calls, True))
    assert res["stopped"] == "cancelled" and res["steps"] == 0
    assert be.read_plan() == plan_before and be.commits == 0
    assert asm.auto(1)["committed"] == 1


def _block_plan(be: MemoryBackend, leaves: list[tuple[str, list[str]]]) -> None:
    """Replace the plan's clusters by a block ``blk`` of the given leaves (by reference); the other clusters
    keep their remaining members, as roots. Progress starts over, as after a plan replace."""
    from copperlint.intent.assembly import model

    key = {fp.ref: fp.key for fp in be.static.footprints}
    doc = be.read_plan() or {}
    used = {key[r] for _c, refs in leaves for r in refs}
    base = {
        k: v
        for k, v in doc["clusters"][0].items()
        if k not in ("id", "parent", "seed", "members", "label", "kind")
    }
    rest = []
    for c in doc["clusters"]:
        members = [m for m in c["members"] if m["id"] not in used]
        if members and (c.get("seed") or {}).get("id") not in used:
            rest.append({**c, "members": members, "parent": None, "status": "todo"})
    out = [
        {**base, "id": "blk", "label": "blk", "parent": None, "kind": "block", "seed": None, "members": []}
    ]
    for cid, refs in leaves:
        seed = {"id": key[refs[0]], "ref": refs[0]}
        members = [{"id": key[r], "ref": r} for r in refs]
        out.append(
            {
                **base,
                "id": cid,
                "label": cid,
                "parent": "blk",
                "kind": "glue",
                "seed": seed,
                "members": members,
            }
        )
    doc["clusters"] = out + rest
    doc.pop("progress", None)
    be.write_plan(model.normalize(doc, be.static))


def test_a_placed_block_split_another_way_is_restaged_in_place_without_rollbacks(tmp_path: Path) -> None:
    """A block placed by a full run, then split another way (its parts are on the board now): the restage
    builds in place and stays gate-neutral, so no step is rolled back, and no part is held."""
    be = MemoryBackend.load(_board(tmp_path, "i2c-moisture-sensor", None))
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    _block_plan(be, [("l1", ["IC1", "C1"]), ("l2", ["R1", "R2"])])
    asm = Assembler(be)
    res = asm.auto(200)
    assert res["stopped"] == "done" and res["rolled_back"] == 0
    assert not (be.read_plan() or {})["progress"].get("held")
    hard = be.snapshot().hard
    _block_plan(be, [("n1", ["IC1", "C1", "R1"]), ("n2", ["R2"])])
    asm = Assembler(be)
    res = asm.auto(200)
    assert res["stopped"] == "done" and res["rolled_back"] == 0
    prog = (be.read_plan() or {})["progress"]
    assert not prog.get("held")
    assert [e["result"] for e in prog["log"] if e["step_id"].startswith("st:n1")] == ["committed"]
    assert be.snapshot().hard <= hard


def test_auto_stops_on_a_card_that_needs_a_person_and_never_repeats_a_split(tmp_path: Path) -> None:
    """A step that failed for an agent twice waits for a person: auto stops there without answering. A split
    always changes the plan (a cluster too small to split is refused, never a no-op), so the next card is
    another step; and a backend that escalates ends the run at once."""
    from copperlint.assembling import AssemblyError, AssemblyHalted
    from copperlint.intent.assembly import model

    be = MemoryBackend.load(_board(tmp_path, "i2c-moisture-sensor", None), None)
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)

    def members(step_id: str) -> tuple[int, bool]:
        cs = (be.read_plan() or {})["clusters"]
        c = next(c for c in cs if c["id"] == step_id.split(":")[1])
        return len(c["members"]), c.get("kind") == "block" or any(k.get("parent") == c["id"] for k in cs)

    card = asm.card()
    assert card["phase"] == "stage" and members(card["step_id"]) == (3, False)
    before = model.plan_hash(be.read_plan() or {})
    out = asm.answer(card["step_id"], "split", source="policy")
    assert out["result"] == "edited" and out["plan_hash"] != before
    card = asm.card()
    assert card["phase"] == "stage" and members(card["step_id"])[0] < 3 and not members(card["step_id"])[1]
    before = model.plan_hash(be.read_plan() or {})
    with pytest.raises(AssemblyError):
        asm.answer(card["step_id"], "split", source="policy")
    assert model.plan_hash(be.read_plan() or {}) == before

    card = asm.card()
    doc = be.read_plan() or {}
    doc["progress"]["fails"][card["step_id"].rsplit(":", 1)[0]] = 2
    be.write_plan(doc)
    asm = Assembler(be)
    assert asm.card()["needs_person"] is True
    log = len((be.read_plan() or {})["progress"]["log"])
    res = asm.auto(50)
    assert res["stopped"] == "needs_person" and res["steps"] == 0
    assert len((be.read_plan() or {})["progress"]["log"]) == log

    doc = be.read_plan() or {}
    doc["progress"]["fails"] = {}
    be.write_plan(doc)

    def halt(*_a: object, **_k: object) -> object:
        raise AssemblyHalted("escalated", "the session escalated")

    be.commit = halt  # type: ignore[method-assign]
    asm = Assembler(be)
    res = asm.auto(50)
    assert res["stopped"] == "escalated" and res["steps"] == 0


@pytest.mark.parametrize("name", ["i2c-moisture-sensor", "n0183to2k"])
def test_floor_candidates_rank_as_fresh_keys_rank_them(tmp_path: Path, name: str) -> None:
    """Floor candidates are settled on one shared objective, whose running soft cost differs from a fresh
    one in the last bits; candidates that tie exactly must still come in site order (as when each was
    judged on a fresh objective): their order is that of their fresh keys, the soft cost rounded to
    SOFT_TIE decimals, then the site."""
    from copperlint.solver.assemble.body import SOFT_TIE
    from copperlint.solver.place.config import PlaceConfig
    from copperlint.solver.place.objective import Objective
    from copperlint.tools.bench_prepare import prepare_board

    prep = prepare_board(FIXTURES[name], tmp_path / "prepared")
    be = MemoryBackend.load(prep.path, "jlcpcb_2l_standard")
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)
    cfg = PlaceConfig(drift_check="off")
    floors = 0
    for _ in range(80):
        card = asm.card()
        if card["status"] != "ready":
            break
        prep_ = asm._prep  # pyright: ignore[reportPrivateUsage]
        if card["phase"] == "floor" and prep_ is not None and len(prep_.candidates) > 1:
            snap = be.snapshot()
            keys = []
            for c in prep_.candidates:
                x, y, rot = snap.placement.x.copy(), snap.placement.y.copy(), snap.placement.rot.copy()
                for r, q in c.poses.items():
                    x[r], y[r], rot[r] = q
                pl = replace(snap.placement, x=x, y=y, rot=rot)
                k = Objective.create(snap.static, pl, snap.routing, dict(snap.intent), snap.fab, snap.ruleset,
                                     snap.facts, cfg).key()  # fmt: skip
                keys.append(((k[0], k[1], round(k[2], SOFT_TIE)), c.new_hard, c.frame))
            assert keys == sorted(keys), card["step_id"]
            floors += 1
        asm.auto(1)
    assert floors >= 2


def test_a_fixed_row_moved_in_a_floor_candidate_is_never_held(tmp_path: Path) -> None:
    """A floor candidate that names a locked lead at another pose: the commit leaves the lead where it is,
    and the body is stored from the poses committed, so no later step takes the lead for a part a person
    moved (it would be added to ``progress.held``). The routing is dropped: copper would hold the parts."""
    import numpy as np

    from copperlint.core.model import Routing

    be = MemoryBackend.load(FIXTURES["i2c-moisture-sensor"], None)
    be.routing = Routing()
    ic1 = next(i for i, fp in enumerate(be.static.footprints) if fp.ref == "IC1")
    locked = be.placement.locked.copy()
    locked[ic1] = True
    be.placement = replace(be.placement, locked=np.asarray(locked))
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    pose = (int(be.placement.x[ic1]), int(be.placement.y[ic1]), int(be.placement.rot[ic1]))
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    card = asm.card()
    while card["phase"] != "floor":
        asm.auto(1)
        card = asm.card()
    cid = card["step_id"].split(":")[1]
    assert (be.read_plan() or {})["progress"]["bodies"][cid]["lead"] == be.static.footprints[ic1].key
    prep = asm._prep  # pyright: ignore[reportPrivateUsage]
    assert prep is not None
    c0 = prep.candidates[0]
    dx = 5_000_000  # beyond the grid tolerance of the repair
    poses = {**c0.poses, ic1: (c0.poses[ic1][0] + dx, c0.poses[ic1][1], c0.poses[ic1][2])}
    prep.candidates = (
        replace(c0, poses=poses, frame=(c0.frame[0] + dx, *c0.frame[1:])),
        *prep.candidates[1:],
    )
    assert asm.answer(card["step_id"], "choose", index=0, source="policy")["result"] == "committed"
    assert asm.auto(200)["stopped"] == "done"
    assert not (be.read_plan() or {})["progress"].get("held")
    assert (int(be.placement.x[ic1]), int(be.placement.y[ic1]), int(be.placement.rot[ic1])) == pose


@pytest.mark.parametrize("placement", ["trusted", "untrusted"])
def test_an_untrusted_placement_is_staged_fresh_and_locked_parts_stay(tmp_path: Path, placement: str) -> None:
    """The fixture as found (R9's tracks removed: fully routed, copper would hold every part and the run would
    stop at once), with IC1 locked. Trusted: the leaves are built in place around their seeds on the board.
    Untrusted: no leaf is built around where its parts were found (each is staged beside, or placed fresh in
    place where beside would add HARD findings); the locked part never moves, no step is rolled back and the
    run ends no worse."""
    import numpy as np

    be = MemoryBackend.load(FIXTURES["i2c-moisture-sensor"], None)
    be.routing = copper_freed(be.static, be.placement, be.routing, "R9")
    ic1 = next(i for i, fp in enumerate(be.static.footprints) if fp.ref == "IC1")
    locked = be.placement.locked.copy()
    locked[ic1] = True
    be.placement = replace(be.placement, locked=np.asarray(locked))
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    start = be.placement
    hard0 = be.snapshot().hard
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[{"op": "params", "params": {"placement": placement}}],
                expected=None, dry_run=False)  # fmt: skip
    notes = []
    for _ in range(200):
        card = asm.card()
        if card["status"] != "ready":
            break
        if card["phase"] == "stage":
            notes.append(card.get("note", ""))
        assert asm.auto(1)["stopped"] in ("max_steps", "done")
    prog = (be.read_plan() or {})["progress"]
    assert asm.card()["status"] == "done"
    assert not [e for e in prog["log"] if e["result"] == "rolled_back"]
    assert be.snapshot().hard <= hard0
    pose = (int(start.x[ic1]), int(start.y[ic1]), int(start.rot[ic1]))
    assert (int(be.placement.x[ic1]), int(be.placement.y[ic1]), int(be.placement.rot[ic1])) == pose
    if placement == "trusted":
        assert "built in place" in notes
    else:
        assert "built in place" not in notes and notes


def test_an_answer_to_a_card_prepared_before_a_hold_is_refused_as_stale(tmp_path: Path) -> None:
    """A part of the waiting step is held after its card was prepared (as the window's hold does): an answer
    that names no card id (an MCP client, the chat) is refused as stale, as after a board change, instead of
    committing poses solved around other fixed parts. The card prepared again leaves the held part."""
    from copperlint.assembling import AssemblyError

    be = MemoryBackend.load(_board(tmp_path, "i2c-moisture-sensor", None))
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    card = asm.card()
    for _ in range(50):
        if card["status"] != "ready" or (card["phase"] == "stage" and len(card["cluster"]["members"]) > 1):
            break
        assert asm.auto(1)["stopped"] in ("max_steps", "done")
        card = asm.card()
    assert card["phase"] == "stage", card
    ref = card["cluster"]["members"][-1][0]
    r = next(i for i, fp in enumerate(be.static.footprints) if fp.ref == ref)
    be._snap = replace(be.snapshot(), frozen=frozenset({r}))  # pyright: ignore[reportPrivateUsage]
    pl = be.placement
    before = (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]))
    with pytest.raises(AssemblyError) as exc:
        asm.answer(card["step_id"], "accept", source="policy")
    assert exc.value.code == "stale_state"
    again = asm.card()
    assert again["step_id"] == card["step_id"] and again["card_id"] != card["card_id"]
    assert asm.answer(again["step_id"], "accept", source="policy")["result"] in ("committed", "rolled_back")
    pl = be.placement
    assert (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r])) == before
