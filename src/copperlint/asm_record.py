"""``python -m copperlint.chat.asm_eval record BOARD --out STEPS.jsonl``: a step log with option labels.

An offline assembly session walks the default policy over an in-memory copy of the board (the board file is
only read). At every stage, floor and fill step, each option of the card's menu is applied to its own copy of
the session, the default policy then runs on (to the end, or ``--horizon`` steps), and the lint of the result
scores the option: ``(hard, hard_magnitude, soft_cost)``, lower is better. The lines are
``copperlint/assembly-steps@0`` with a ``labels`` object, so ``asm_eval replay`` reads them.

The file holds no clock value and every search stops on a work budget, so the same board, plan and seed give
the same bytes; a step or a roll-out that the wall-clock safety stop cut is marked ``time_capped``. A step log
holds part references, values and net names of the board, so it stays on the machine.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, TextIO

from copperlint.assemble_cli import (
    DEFAULT_MAX_STEPS,
    PLAN_DIR,
    OfflineBackend,
    _initial_plan,  # pyright: ignore[reportPrivateUsage]
)
from copperlint.assembling import Assembler, AssemblyError
from copperlint.chat import asm_prompt as ap
from copperlint.core.model import static_hash
from copperlint.intent.assembly import model
from copperlint.pipeline import PipelineError

__all__ = ["record", "run"]

STEPS_SCHEMA: Final = "copperlint/assembly-steps@0"
RECORDED_PHASES: Final = ("stage", "floor", "fill")
_SCORE: Final = ("hard", "hard_magnitude", "soft_cost")

JsonDict = dict[str, Any]


class _Scratch(OfflineBackend):
    """The offline backend with the plan in memory only, so that it can be forked."""

    def write_plan(self, doc: dict[str, Any]) -> None:
        self.plan = copy.deepcopy(doc)

    def fork(self) -> _Scratch:
        twin = copy.copy(self)  # placements and lint reports are replaced, never changed in place
        twin.plan = copy.deepcopy(self.plan)
        return twin


@dataclass
class _Session:
    be: _Scratch
    asm: Assembler

    def fork(self) -> _Session:
        """An independent copy that keeps the prepared step, so an option is applied without a new search."""
        be = self.be.fork()
        asm = Assembler(be, max_step_cap_s=self.asm.max_step_cap_s, clock=self.asm.clock)
        asm._prep = self.asm._prep  # pyright: ignore[reportPrivateUsage]
        return _Session(be, asm)

    def score(self) -> JsonDict:
        summary = self.be.lint_body()["summary"]
        return {k: summary[k] for k in _SCORE}


def _try_option(
    session: _Session, card: Mapping[str, Any], item: ap.MenuItem, horizon: int | None
) -> tuple[JsonDict, _Session | None, JsonDict]:
    """``(label, the session right after the answer, the answer's result)``."""
    trial = session.fork()
    label: JsonDict = {"i": item.i}
    try:
        out = trial.asm.answer(str(card["step_id"]), item.answer, index=item.index, source="policy")
    except AssemblyError as exc:
        return {**label, "error": exc.code}, None, {}
    after = trial.fork()
    try:
        res = trial.asm.auto(DEFAULT_MAX_STEPS if horizon is None else horizon)
    except AssemblyError as exc:
        return {**label, "error": exc.code}, after, out
    label.update(trial.score(), steps=res["steps"], stopped=res["stopped"])
    if res["time_capped"]:
        label["time_capped"] = True
    return label, after, out


def _best(labels: Sequence[Mapping[str, Any]], default: int) -> int | None:
    """The option with the lowest score; a roll-out that stopped early (a person is needed, blocked) ranks
    after every other one. Ties go to the default, then to the menu order."""
    scored = [x for x in labels if "error" not in x]
    if not scored:
        return None

    def key(x: Mapping[str, Any]) -> tuple[Any, ...]:
        early = x["stopped"] not in ("done", "max_steps")
        return (early, *(x[k] for k in _SCORE), x["i"] != default, x["i"])

    return int(min(scored, key=key)["i"])


def _write_line(out: TextIO, doc: Mapping[str, Any]) -> None:
    out.write(json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n")
    out.flush()


def record(
    board: Path,
    out: TextIO,
    *,
    plan: Mapping[str, Any] | None = None,
    intent: Path | None = None,
    fab: str | None = None,
    seed: int | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    horizon: int | None = None,
    ops: Sequence[Mapping[str, Any]] = (),
) -> JsonDict:
    """Write the step log of one default-policy run of ``board`` to ``out``; returns counts.

    ``plan``: the plan document (else a proposal). ``ops``: plan edits applied first. ``max_steps``: steps
    walked. ``horizon``: policy steps rolled out after an option (``None``: to the end)."""
    be = _Scratch(board, Path(PLAN_DIR), intent, fab)  # the plan path is never written
    session = _Session(be, Assembler(be))
    if plan is not None:
        be.write_plan(model.normalize(dict(plan), be.static))
    else:
        session.asm.propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)
    edits = [dict(o) for o in ops]
    if seed is not None:
        edits.append({"op": "params", "params": {"seed": seed}})
    if edits:
        session.asm.propose(start=None, replace=False, ops=edits, expected=None, dry_run=False)
    _write_line(
        out,
        {
            "schema": STEPS_SCHEMA,
            "kind": "header",
            "source": "record",
            "prompt_version": ap.ASM_PROMPT_VERSION,
            "board": {"file": board.name, "static_hash": static_hash(be.static)},
            "plan_hash": session.asm.card().get("plan_hash"),
            "model": None,
        },
    )
    counts: JsonDict = {"steps": 0, "recorded": 0, "options": 0, "time_capped": 0, "stopped": "max_steps"}
    while counts["steps"] < max_steps:
        card = copy.deepcopy(session.asm.card())
        if card["status"] != "ready":
            counts["stopped"] = "done" if card["status"] == "done" else str(card.get("blocked"))
            break
        if card.get("needs_person"):
            counts["stopped"] = "needs_person"
            break
        if card["phase"] not in RECORDED_PHASES:  # anchor and refine have no menu
            res = session.asm.auto(1)
            counts["steps"] += res["steps"]
            if not res["steps"]:
                counts["stopped"] = res["stopped"]
                break
            continue
        summary = session.asm.summary()
        menu = ap.build_menu(card)
        default = ap.default_index(card, menu)
        if default < 0:
            counts["stopped"] = "needs_person"
            break
        labels: list[JsonDict] = []
        chosen: tuple[_Session, JsonDict] | None = None
        before = session.score()
        for item in menu:
            label, after, result = _try_option(session, card, item, horizon)
            labels.append(label)
            if item.i == default and after is not None:
                chosen = (after, result)
        capped = bool(card.get("time_capped")) or any(x.get("time_capped") for x in labels)
        result = chosen[1] if chosen else {}
        _write_line(
            out,
            {
                "kind": "step",
                "step_id": card["step_id"],
                "phase": card["phase"],
                "card": card,
                "summary": summary,
                "default": default,
                "menu": [m.as_json() for m in menu],
                "answer": default if chosen else None,
                "by": "policy",
                "invalid": 0,
                "result": result.get("result"),
                "hard_before": result.get("hard_before"),
                "hard_after": result.get("hard_after"),
                "tokens": None,
                "labels": {
                    "horizon": horizon,
                    "before": before,
                    "options": labels,
                    "best": _best(labels, default),
                    "time_capped": capped,
                },
            },
        )
        counts["recorded"] += 1
        counts["options"] += len(labels)
        counts["time_capped"] += int(capped)
        if chosen is None:
            counts["stopped"] = str(labels[default].get("error"))
            break
        session = chosen[0]
        counts["steps"] += 1
    return counts


def run(ns: argparse.Namespace) -> int:
    """The ``record`` command: 0 written, 2 usage or input error."""
    board: Path | None = ns.board
    out: Path | None = ns.out
    try:
        if board is None or out is None:
            raise PipelineError("record needs a board and --out STEPS.jsonl")
        if out.suffix != ".jsonl" or out.resolve() == board.resolve():
            raise PipelineError("--out must be a .jsonl file")
        if ns.max_steps < 1 or (ns.horizon is not None and ns.horizon < 0):
            raise PipelineError("--max-steps must be at least 1, --horizon at least 0")
        if not board.is_file():
            raise PipelineError(f"no board file {board}")
        intent = ns.intent
        if intent is None:
            cand = board.parent / PLAN_DIR / "design_intent.yaml"
            intent = cand if cand.is_file() else None
        plan, _ = _initial_plan(ns, board)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8", newline="\n") as fh:
            counts = record(
                board,
                fh,
                plan=plan,
                intent=intent,
                fab=ns.fab,
                seed=ns.seed,
                max_steps=ns.max_steps,
                horizon=ns.horizon,
            )
    except AssemblyError as exc:
        print(f"asm_eval: {exc.code}: {exc.message}", file=sys.stderr)
        return 2
    except (PipelineError, ValueError, OSError) as exc:
        print(f"asm_eval: {exc}", file=sys.stderr)
        return 2
    print(
        f"recorded {counts['recorded']} steps with {counts['options']} scored options, "
        f"stopped: {counts['stopped']}; wrote {out}"
    )
    if counts["time_capped"]:
        print(f"{counts['time_capped']} steps were cut by time: their lines are not reproducible")
    return 0
