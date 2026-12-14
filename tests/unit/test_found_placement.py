"""The per-board switch "ignore the current placement" (``project.found_placement`` of the intent file):
the helper, the schema, the flow read from a board file, the assembly's effective placement and the plan it
writes, and that the lint judges the same findings with or without it."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from assembly_support import FAST_PARAMS, FIXTURES
from jsonschema import Draft202012Validator

from copperlint.assembling import Assembler
from copperlint.flow.cli import flow_for_board
from copperlint.intent.assembly import model
from copperlint.intent.found import KEY, found_placement
from copperlint.pipeline import lint_board

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.assembly.memory import MemoryBackend  # noqa: E402

BOARD = FIXTURES["i2c-moisture-sensor"]
IGNORE = {"project": {"name": "t", KEY: "ignore"}}


def test_the_switch_is_ignore_only_when_the_intent_says_so() -> None:
    assert found_placement(None) == "keep"
    assert found_placement({}) == "keep"
    assert found_placement({"project": {"name": "t"}}) == "keep"
    assert found_placement({"project": {"name": "t", KEY: "keep"}}) == "keep"
    assert found_placement({"project": {"name": "t", KEY: "maybe"}}) == "keep"
    assert found_placement(IGNORE) == "ignore"


def test_the_intent_schema_knows_the_field_and_nothing_else_slips_in() -> None:
    schema = json.loads((ROOT / "schemas" / "intent.schema.json").read_text("utf-8"))
    v = Draft202012Validator(schema)

    def errors(project: dict[str, Any]) -> list[str]:
        doc = {"schema": "copperlint/intent@0", "project": {"name": "t", **project}}
        return [e.message for e in v.iter_errors(doc)]

    assert errors({KEY: "ignore"}) == [] and errors({KEY: "keep"}) == []
    assert errors({KEY: "maybe"})
    assert errors({"found": "ignore"})


def _intent_file(tmp_path: Path, board: Path, mode: str | None) -> Path:
    path = tmp_path / "copperlint" / "design_intent.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    project: dict[str, Any] = {"name": "t"}
    if mode is not None:
        project[KEY] = mode
    path.write_text(yaml.safe_dump({"schema": "copperlint/intent@0", "project": project}), "utf-8")
    return path


def test_the_flow_of_a_board_file_starts_fresh_and_the_lint_does_not_care(tmp_path: Path) -> None:
    keep = _intent_file(tmp_path / "keep", BOARD, None)
    ign = _intent_file(tmp_path / "ign", BOARD, "ignore")
    kept = flow_for_board(BOARD, intent=keep)
    fresh = flow_for_board(BOARD, intent=ign)
    assert "found_placement" not in kept and fresh["found_placement"] == "ignore"
    place = next(s for s in fresh["stages"] if s["id"] == "place")
    assert place["status"] == "todo" and place["summary"].startswith("Starting fresh: ")
    assert "(current positions ignored)" in place["summary"]
    refine = next(s for s in fresh["stages"] if s["id"] == "refine")
    assert refine["status"] == "waiting"
    # the lint judges the same findings: no rule reads the switch
    a = lint_board(BOARD, intent=keep).report["body"]
    b = lint_board(BOARD, intent=ign).report["body"]
    assert a["violations"] == b["violations"] and a["summary"] == b["summary"]


@pytest.fixture
def placed() -> Any:
    def make(mode: str | None) -> MemoryBackend:
        return MemoryBackend.load(BOARD, intent=_proj(mode))

    return make


def _proj(mode: str | None) -> dict[str, Any]:
    return {"project": {"name": "t", **({KEY: mode} if mode else {})}}


def test_a_new_plan_is_written_untrusted_only_while_the_switch_is_on(placed: Any) -> None:
    for mode, want in ((None, None), ("keep", None), ("ignore", "untrusted")):
        be = placed(mode)
        Assembler(be).propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)
        doc = be.read_plan() or {}
        assert doc["params"].get("placement") == want, mode


def test_the_switch_overrides_a_trusted_plan_without_touching_its_file_or_hash(placed: Any) -> None:
    be = placed(None)
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    doc = be.read_plan() or {}
    assert "placement" not in doc["params"]  # trusted, the default
    ctx = asm._load()  # pyright: ignore[reportPrivateUsage]
    assert ctx is not None and ctx.plan.params.placement == "trusted" and not ctx.overridden
    assert "found_placement" not in asm.card()

    on = placed("ignore")
    on.write_plan(doc)  # the same plan file, now read while the switch is on
    asm2 = Assembler(on)
    ctx2 = asm2._load()  # pyright: ignore[reportPrivateUsage]
    assert ctx2 is not None and ctx2.overridden
    assert ctx2.plan.params.placement == "untrusted"
    assert ctx2.plan.plan_hash == ctx.plan.plan_hash == model.plan_hash(doc)  # an approved plan stays valid
    assert on.read_plan() == doc  # the file is never rewritten for the switch
    # the step itself: the trusted plan builds the first leaf where its seed stands, the switch stages it anew
    keep_step, fresh_step = asm.prepare(ctx), asm2.prepare(ctx2)
    assert keep_step is not None and fresh_step is not None
    assert keep_step.card["note"] == "built in place"
    assert fresh_step.card["note"] == "placed fresh in place"
    card = asm2.card()
    assert card["found_placement"] == "ignore" and card["placement_effective"] == "untrusted"


def test_an_untrusted_plan_is_not_called_overridden(placed: Any) -> None:
    be = placed("ignore")
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    ctx = asm._load()  # pyright: ignore[reportPrivateUsage]
    assert ctx is not None and not ctx.overridden and ctx.plan.params.placement == "untrusted"
