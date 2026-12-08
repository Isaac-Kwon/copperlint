"""Staged assembly on a board whose parts all start off the board (as after Update PCB), with one part the
person already put on the board: no step may be rolled back by the HARD gate, edge connectors are put on the
edge, and the run ends no worse than it started."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from assembly_support import FAST_PARAMS, FIXTURES, stripped_text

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
    # no staging step is rolled back (the bug: staging a part that sat on the board added a HARD-OUTLINE
    # finding). A floor step may be: its candidates are scored without the routing-tier HARD rules
    # (VIA-IN-PAD) that the full lint of the gate counts; the gate then rolls it back and the policy goes on.
    assert not [e for e in log if e["step_id"].startswith(("an:", "st:")) and e["result"] == "rolled_back"]
    assert res["rolled_back"] <= 1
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
