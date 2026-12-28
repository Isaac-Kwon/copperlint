"""``copperlint assemble BOARD --out DIR``: staged assembly of a board, offline, on a separate copy.

The command builds (or reads) the assembly plan, runs the default policy of the assembly runner
(``copperlint.assembling``) over an in-memory board and writes, into ``DIR`` only: the placed copy of the
board, the plan file (``DIR/copperlint/assembly.yaml``) and a short report (Markdown and JSON).
The source board is only read. Every step is one commit with the HARD gate: a step that would raise the
HARD count is rolled back, as in a live session (I-12).

``--candidates N`` assembles N - 1 further times towards floorplans of the first result, routes every
placement and keeps the one that routes best (``copperlint.assemble_candidates``); the placed and routed
copies of all of them stay in ``DIR/candidates/<n>/``.

Exit codes: 0 no HARD finding involves a movable part, 1 some does, 2 usage or input error.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import numpy as np

from copperlint import __version__, assemble_candidates
from copperlint.assembling import Assembler, AssemblyError, Commit, Pose, Snapshot
from copperlint.core.model import Placement
from copperlint.intent.assembly import model
from copperlint.io.kicad_file.writer import patch_board
from copperlint.part_gap import board_gap
from copperlint.pipeline import (
    PipelineError,
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _load_text_and_board,  # pyright: ignore[reportPrivateUsage]
    default_ruleset,
    load_fab,
    load_intent,
)
from copperlint.rules.engine import lint
from copperlint.solver.actions import frozen_rows
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.classify import split_hard
from copperlint.solver.place.constraints import build_constraints

EXIT_CLEAN: Final = 0
EXIT_HARD: Final = 1
EXIT_ERROR: Final = 2
REPORT_SCHEMA: Final = "copperlint/assemble-report@0"
DEFAULT_MAX_STEPS: Final = 100_000
ACTOR: Final = "cli:assemble"
PLAN_DIR: Final = "copperlint"
PLAN_NAME: Final = "assembly.yaml"


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "assemble",
        help="place a large board in steps (smallest clusters first); writes a separate copy",
    )
    p.add_argument("board", type=Path)
    p.add_argument("--out", type=Path, required=True, help="output folder (not the board's own folder)")
    p.add_argument(
        "--plan",
        type=Path,
        help="assembly plan to use (default: <board dir>/copperlint/assembly.yaml, else a proposal)",
    )
    p.add_argument(
        "--propose", action="store_true", help="make a new plan from the proposer, ignore any file"
    )
    p.add_argument("--policy", choices=("default",), default="default", help="step policy (default: default)")
    p.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS, help="stop after this many steps")
    p.add_argument("--seed", type=int, help="seed of the plan (default: the plan's own, 1 in a proposal)")
    p.add_argument(
        "--time-cap",
        type=float,
        metavar="SECONDS",
        help="stop starting new steps after this many seconds (the result is then not reproducible)",
    )
    p.add_argument(
        "--intent", type=Path, help="design intent YAML (default: <board dir>/copperlint/design_intent.yaml)"
    )
    p.add_argument("--fab", help="fab profile name or path")
    p.add_argument(
        "--candidates",
        type=int,
        default=1,
        metavar="N",
        help=f"assemble N ways (1..{assemble_candidates.MAX}), route each and keep the one that routes best; "
        "takes several times as long (default: 1, no routing)",
    )
    p.add_argument(
        "--candidates-lns",
        action="store_true",
        help="route the candidates with the large-neighbourhood search, as `route --lns` does",
    )
    p.add_argument("--overwrite-copy", action="store_true", help="replace an existing output copy")


# ---------------------------------------------------------------------------------------------------- backend


class OfflineBackend:
    """The runner's ``Backend`` over an in-memory board: poses change in memory, the plan is kept in memory
    and written to the output folder after every change. Nothing here touches the source board."""

    actor = ACTOR

    def __init__(self, board: Path, plan_out: Path, intent_path: Path | None, fab: str | Path | None) -> None:
        self.board = board
        self.plan_out = plan_out
        _, read = _load_text_and_board(board)
        self.raw = board.read_bytes().decode("utf-8")
        self.read = read
        self.static, self.start, self.routing = read.static, read.placement, read.routing
        self.intent = load_intent(intent_path)
        self.fab = load_fab(fab)
        self.ruleset = default_ruleset()
        self.facts = _board_provider(self.raw, read, None)(self.static, self.start, self.routing, self.intent)
        self.placement: Placement = self.start
        self.plan: dict[str, Any] | None = None
        self._report: dict[str, Any] | None = None
        self._report_for: Placement | None = None
        self._clock = time.monotonic

    # -- lint of the current state
    def _lint(self, pl: Placement) -> dict[str, Any]:
        if self._report is not None and self._report_for is pl:
            return self._report
        rep = lint(self.static, pl, self.routing, self.intent, self.fab, self.ruleset, facts=self.facts)
        self._report, self._report_for = rep, pl
        return rep

    def lint_body(self, pl: Placement | None = None) -> dict[str, Any]:
        return self._lint(pl if pl is not None else self.placement)["body"]

    def movable_hard(self, pl: Placement | None = None) -> int:
        cons = build_constraints(
            self.static, pl or self.placement, self.routing, self.intent, self.facts, PlaceConfig()
        )
        return len(split_hard(self.static, cons, self.lint_body(pl)).movable)

    # -- Backend protocol
    def snapshot(self) -> Snapshot:
        body = self.lint_body()
        # ``frozen`` is the session's holds, and an offline run has none: the runner reads the locks and
        # anchors from the board and the intent itself
        return Snapshot(
            self.static, self.placement, self.routing, self.intent, self.fab, self.ruleset, self.facts,
            frozenset(), frozenset(), str(body["state_hash"]), int(body["summary"]["hard"]), self.board.name,
            track_gap_nm=board_gap(self.board),
        )  # fmt: skip

    def read_plan(self) -> dict[str, Any] | None:
        return copy.deepcopy(self.plan) if self.plan is not None else None

    def write_plan(self, doc: dict[str, Any]) -> None:
        self.plan = copy.deepcopy(doc)
        self.plan_out.parent.mkdir(parents=True, exist_ok=True)
        self.plan_out.write_text(model.dumps(doc), encoding="utf-8", newline="\n")

    def plan_path(self) -> str:
        return str(self.plan_out)

    def commit(
        self, poses: Mapping[int, Pose], label: str, release: Sequence[int], expected_state: str
    ) -> Commit:
        before = self.lint_body()
        if str(before["state_hash"]) != expected_state:
            raise AssemblyError("stale_state", "the board changed since the card", retryable=True)
        h0 = int(before["summary"]["hard"])
        why = frozen_rows(self.static, self.placement, self.intent)
        locked = {r for r, w in why.items() if w != "anchor"}  # the anchor step moves anchored parts
        move = {r: p for r, p in sorted(poses.items()) if r not in locked or r in release}
        if not move:
            return Commit(True, h0, h0, 0)
        x, y, rot = self.placement.x.copy(), self.placement.y.copy(), self.placement.rot.copy()
        for r, (px, py, pr) in move.items():
            x[r], y[r], rot[r] = px, py, pr % 360_000
        new = Placement(
            x, y, rot, np.asarray(self.placement.side), self.placement.locked, self.placement.outline
        )
        h1 = int(self.lint_body(new)["summary"]["hard"])
        if h1 > h0:  # I-12: the step is rolled back when the HARD count rises
            self._report, self._report_for = None, None
            return Commit(False, h0, h1, 0)
        self.placement = new
        return Commit(True, h0, h1, len(move))

    def now(self) -> str | None:
        return None


# ---------------------------------------------------------------------------------------------------- run


def check_out(board: Path, out: Path, overwrite_copy: bool) -> Path:
    """The path of the placed copy; refuses every output that is not a separate folder."""
    from copperlint.pipeline import ROOT

    b, o = board.resolve(), out.resolve()
    if o == b or o.is_file():
        raise PipelineError("--out must be a folder, not the board file")
    if o == b.parent:
        raise PipelineError("refusing to write next to the source board; give a separate output folder")
    copy_path = o / b.name
    if copy_path == b:
        raise PipelineError("refusing to write the input board")
    for private in (ROOT / "private", ROOT / "docs" / "private"):
        if o == private.resolve() or private.resolve() in o.parents:
            raise PipelineError("refusing to write inside a private folder")
    if copy_path.exists() and not overwrite_copy:
        raise PipelineError(f"{copy_path} exists; use --overwrite-copy to replace it")
    return copy_path


def _initial_plan(ns: argparse.Namespace, board: Path) -> tuple[dict[str, Any] | None, str]:
    """``(plan document or None, where it came from)``."""
    if ns.propose:
        return None, "proposal"
    path = ns.plan if ns.plan is not None else board.parent / PLAN_DIR / PLAN_NAME
    if ns.plan is not None and not path.is_file():
        raise PipelineError(f"no plan file {path}")
    if not path.is_file():
        return None, "proposal"
    try:
        doc = model.loads(path.read_text(encoding="utf-8"), is_json=path.suffix == ".json")
    except (OSError, UnicodeDecodeError, model.PlanError) as exc:
        raise PipelineError(f"cannot read plan {path}: {exc}") from exc
    doc = dict(doc)
    doc.pop("progress", None)  # a new run on a separate copy starts from the plan, not from old progress
    return doc, str(path)


def assemble_board(ns: argparse.Namespace) -> dict[str, Any]:
    board: Path = ns.board
    copy_path = check_out(board, ns.out, ns.overwrite_copy)
    if ns.plan is not None and ns.propose:
        raise PipelineError("give --plan or --propose, not both")
    if ns.max_steps < 1:
        raise PipelineError("--max-steps must be at least 1")
    if not 1 <= ns.candidates <= assemble_candidates.MAX:
        raise PipelineError(f"--candidates must be 1..{assemble_candidates.MAX}")
    if ns.candidates_lns and ns.candidates == 1:
        raise PipelineError("--candidates-lns needs --candidates 2 or more")
    intent_path = ns.intent
    if intent_path is None:
        cand = board.parent / PLAN_DIR / "design_intent.yaml"
        intent_path = cand if cand.is_file() else None
    ns.out.mkdir(parents=True, exist_ok=True)
    plan_out = ns.out.resolve() / PLAN_DIR / PLAN_NAME
    be = OfflineBackend(board, plan_out, intent_path, ns.fab)
    t0 = time.monotonic()
    hard0 = int(be.lint_body()["summary"]["hard"])
    movable0 = be.movable_hard()
    doc, source = _initial_plan(ns, board)
    asm = Assembler(be)
    try:
        if doc is not None:
            be.write_plan(model.normalize(doc, be.static))
        else:
            asm.propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)
        if ns.seed is not None:
            asm.propose(start=None, replace=False, ops=[{"op": "params", "params": {"seed": ns.seed}}],
                        expected=None, dry_run=False)  # fmt: skip
        first_plan = copy.deepcopy(be.plan or {})
        cap = ns.time_cap
        res = asm.auto(
            ns.max_steps, cancelled=(lambda: time.monotonic() - t0 > cap) if cap is not None else None
        )
    except AssemblyError as exc:
        raise PipelineError(f"{exc.code}: {exc.message}") from exc
    choice = None
    if ns.candidates > 1:
        choice = _choose(ns, be, first_plan, intent_path, res, time.monotonic() - t0)
        res = choice.chosen.run
        be.placement = assemble_candidates.with_poses(be.start, choice.chosen.poses)
        be.write_plan(choice.chosen.plan)
    wall = time.monotonic() - t0
    body = be.lint_body()
    hard1 = int(body["summary"]["hard"])
    movable1 = be.movable_hard()
    patched = patch_board(be.raw, be.static, be.start, be.placement)
    copy_path.write_bytes(patched.encode("utf-8"))
    for suffix in assemble_candidates.PROJECT_SUFFIXES:  # the placer and the router read them beside the copy
        src, dst = board.with_suffix(suffix), copy_path.with_suffix(suffix)
        if src.is_file() and (ns.overwrite_copy or not dst.exists()):
            dst.write_bytes(src.read_bytes())
    final = be.plan or {}
    clusters = final.get("clusters", [])
    skipped = [c["id"] for c in clusters if c.get("status") == "skipped"]
    counts: dict[str, int] = {}
    for c in clusters:
        counts[c.get("status", "todo")] = counts.get(c.get("status", "todo"), 0) + 1
    moved = [i for i in range(be.placement.n) if _pose(be.placement, i) != _pose(be.start, i)]
    report = {
        "schema": REPORT_SCHEMA,
        "tool": {"name": "copperlint", "version": __version__},
        "board": board.name,
        "output": copy_path.name,
        "plan": {
            "source": source if source == "proposal" else Path(source).name,
            "file": f"{PLAN_DIR}/{PLAN_NAME}",
        },
        "policy": ns.policy,
        "seed": int(final.get("params", {}).get("seed", 1)) if isinstance(final.get("params"), dict) else 1,
        "steps": {
            **{k: res[k] for k in ("steps", "committed", "rolled_back", "skipped", "stopped")},
            "time_capped": len(res["time_capped"]),
        },
        "clusters": {"total": len(clusters), "by_status": dict(sorted(counts.items())), "skipped": skipped},
        "parts_moved": len(moved),
        "hard": {"before": hard0, "after": hard1, "movable_before": movable0, "movable_after": movable1},
        "wall_s": round(wall, 3),
        # the run's --time-cap stopped it, or a step's wall-clock safety stop cut what it committed: either
        # way the result depends on the machine's speed and load
        "time_capped": res["stopped"] == "cancelled" or bool(res["time_capped"]),
    }
    if choice is not None:
        report["candidates"] = {**assemble_candidates.report_rows(choice), "lns": bool(ns.candidates_lns)}
    (ns.out / "assembly-report.json").write_text(
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (ns.out / "assembly-report.md").write_text(report_markdown(report), encoding="utf-8", newline="\n")
    return report


def _choose(
    ns: argparse.Namespace,
    be: OfflineBackend,
    first_plan: dict[str, Any],
    intent_path: Path | None,
    res: dict[str, Any],
    wall: float,
) -> assemble_candidates.Choice:
    """Candidate 0 is the run just made; the others start from the same plan and board."""
    ac = assemble_candidates
    root = ns.out.resolve() / ac.FOLDER
    board = ns.board.resolve()
    first = ac.Candidate(0, ac.poses_of(be.placement), copy.deepcopy(be.plan or {}), res, wall)
    text = patch_board(be.raw, be.static, be.start, be.placement)
    first_copy = ac.write_copy(root / "0", board, text)
    aims = ac.make_targets(Assembler(be), ns.candidates - 1)
    jobs = [
        ac.Job(board, intent_path, ns.fab, first_plan, aim, root / str(i), ns.max_steps, ns.time_cap)
        for i, aim in enumerate(aims, start=1)
    ]
    return ac.choose(first, first_copy, jobs, intent=intent_path, fab=ns.fab, lns=ns.candidates_lns)


def candidate_lines(r: Mapping[str, Any]) -> list[str]:
    """One line per candidate, the kept one marked."""
    cands = r.get("candidates")
    if cands is None:
        return []
    out = [f"candidates routed{' with the large-neighbourhood search' if cands['lns'] else ''}:"]
    for c in cands["rows"]:
        q = c["route"]
        if "same_as" in c:
            text = f"same placement as {c['same_as']}"
        elif q is None:
            text = f"not routed: {c.get('error', 'no result')}"
        else:
            text = f"HARD {q['hard']}, open {q['open']} of {q['connections']}, SOFT {q['soft']:.1f}"
        stop = "" if c["stopped"] == "done" else f", run stopped: {c['stopped']}"
        kept = " <- kept" if c["index"] == cands["chosen"] else ""
        out.append(f"{c['index']} ({c['from']}): {text}{stop}{kept}")
    return out


def _pose(p: Placement, i: int) -> tuple[int, int, int]:
    return int(p.x[i]), int(p.y[i]), int(p.rot[i])


def report_markdown(r: Mapping[str, Any]) -> str:
    s, c, h = r["steps"], r["clusters"], r["hard"]
    lines = [
        f"# Assembly of {r['board']}",
        "",
        f"- Plan: {r['plan']['source']} (written to `{r['plan']['file']}`), "
        f"policy {r['policy']}, seed {r['seed']}",
        f"- Steps: {s['steps']} ({s['committed']} placed, {s['rolled_back']} rolled back, "
        f"{s['skipped']} skipped);"
        f" stopped: {s['stopped']}",
        f"- Clusters: {c['total']} ({', '.join(f'{v} {k}' for k, v in c['by_status'].items()) or 'none'})",
        f"- Skipped clusters: {', '.join(c['skipped']) or 'none'}",
        f"- HARD findings: {h['before']} -> {h['after']}; involving a movable part: "
        f"{h['movable_before']} -> {h['movable_after']}",
        f"- Parts moved: {r['parts_moved']}",
        f"- Time: {r['wall_s']} s" + (" (time cap reached)" if s["stopped"] == "cancelled" else ""),
    ]
    if s.get("time_capped"):
        lines.append(
            f"- {s['time_capped']} steps stopped by their wall-clock safety stop: the result is not"
            " reproducible"
        )
    if s["stopped"] == "copper":
        lines.append(f"- {COPPER_STOP}")
    head, *rows = candidate_lines(r) or [""]
    if rows:
        lines += [f"- {head[0].upper()}{head[1:]}", *(f"  - {x}" for x in rows)]
    return "\n".join([*lines, ""])


COPPER_STOP = "Tracks hold every part the run could move; remove those tracks in KiCad to let them move."


def summary_text(r: Mapping[str, Any]) -> str:
    s, c, h = r["steps"], r["clusters"], r["hard"]
    head, *rows = candidate_lines(r) or [""]
    cands = "\n".join([head, *(f"  {x}" for x in rows)]) + "\n" if rows else ""
    return (
        f"assembled {r['board']}: {s['steps']} steps ({s['committed']} placed, {s['skipped']} skipped, "
        f"{s['rolled_back']} rolled back), stopped: {s['stopped']}\n"
        f"clusters {c['total']}, skipped {len(c['skipped'])}; parts moved {r['parts_moved']}\n"
        f"HARD {h['before']} -> {h['after']}   movable HARD {h['movable_before']} -> {h['movable_after']}   "
        f"time {r['wall_s']} s\n" + cands + (f"{COPPER_STOP}\n" if s["stopped"] == "copper" else "")
    )


def run(ns: argparse.Namespace) -> int:
    try:
        report = assemble_board(ns)
    except (PipelineError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    sys.stdout.write(summary_text(report))
    sys.stdout.write(f"wrote {ns.out}\n")
    return EXIT_HARD if report["hard"]["movable_after"] else EXIT_CLEAN
