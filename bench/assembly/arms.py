"""Arm registry. An arm runs one prepared board and returns a metrics row; stubs skip with a reason.

``assembly`` runs the staged assembly with the default policy over an in-memory backend (``memory.py``) and
returns the scratch row (``hard_movable``, ``hard_mm``, ``soft``, ``hpwl_mm``, ``wall_s``, ``candidates``,
``time_capped``) plus the step counts. To plug in ``assembly-llm``: return the same row and ``llm`` with
``requests``, ``tokens_in``, ``tokens_out``, ``invalid``, and drop the ``skip``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from copperlint.core.geometry import pad_center_on_board
from copperlint.core.units import nm_to_mm
from copperlint.io.kicad_file.writer import patch_board
from copperlint.pipeline import _load_text_and_board  # pyright: ignore[reportPrivateUsage]
from copperlint.placing import place_board
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.classify import split_hard
from copperlint.solver.place.constraints import build_constraints

from .memory import MemoryBackend

MAX_STEPS: Final = 2000
ASSEMBLY_BOX: Final = 10
"""The assembly arm's wall-clock box in scratch time caps: past it the remaining stage and floor steps are
skipped (their parts go to fill), then fill and refine run as usual."""


@dataclass(frozen=True, slots=True)
class RunCfg:
    work: Path
    """Scratch folder for the arm's output copy and result file."""
    seed: int = 1
    time_cap_s: float = 120.0
    max_candidates: int = 2_000_000
    fab: str | None = None


@dataclass(frozen=True, slots=True)
class Arm:
    name: str
    skip: str | None
    run: Callable[[Path, RunCfg], dict[str, Any]]
    llm: bool = False


def hpwl_mm(board: Path) -> float:
    """Sum over nets (plane nets excluded) of the pad bounding box half perimeter, mm."""
    _, read = _load_text_and_board(board)
    static, pl = read.static, read.placement
    planes = {n.name for n in static.nets if n.plane_net}
    pts: dict[str, list[tuple[int, int]]] = {}
    for i, fp in enumerate(static.footprints):
        for pad in fp.pads:
            if pad.net is not None and pad.net not in planes:
                c = pad_center_on_board(pad, int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]), int(pl.side[i]))
                pts.setdefault(pad.net, []).append((int(c[0]), int(c[1])))
    total = 0
    for p in pts.values():
        if len(p) > 1:
            xs, ys = [q[0] for q in p], [q[1] for q in p]
            total += max(xs) - min(xs) + max(ys) - min(ys)
    return round(nm_to_mm(total), 3)


def _default_fab(board: Path) -> str:
    _, read = _load_text_and_board(board)
    return "jlcpcb_4l_standard" if len(read.static.stackup.copper_layers) >= 4 else "jlcpcb_2l_standard"


def _scratch(board: Path, cfg: RunCfg) -> dict[str, Any]:
    cfg.work.mkdir(parents=True, exist_ok=True)
    out = cfg.work / ("scratch-" + board.name)
    fab = cfg.fab or _default_fab(board)
    pc = PlaceConfig(
        mode="scratch", seed=cfg.seed, max_candidates=cfg.max_candidates, time_cap_s=cfg.time_cap_s
    )
    t0 = time.monotonic()
    oc = place_board(board, out, fab=fab, config=pc, overwrite_copy=True)
    wall = time.monotonic() - t0
    b = oc.result["body"]
    s = b["score_after"]
    return {
        "hard_movable": len(b["hard_split"]["after"]["movable"]),
        "hard_total": s["hard"],
        "hard_mm": s["hard_magnitude"],
        "soft": s["soft_cost"],
        "hpwl_mm": hpwl_mm(out),
        "wall_s": round(wall, 2),
        "candidates": sum(int(st["candidates"]) for st in b["stages"]),
        "time_capped": any(st["stopped"] == "time_cap" for st in b["stages"]),
        "unplaceable": len(b["unplaceable"]),
    }


def _assembly(board: Path, cfg: RunCfg) -> dict[str, Any]:
    """The staged assembly run with the default policy (plan proposal, review skipped, ``auto`` to the end).
    The plan's own caps apply per step (default parameters); the whole run is boxed at ``ASSEMBLY_BOX`` times
    ``cfg.time_cap_s`` (then the clusters left are skipped, flagged ``boxed``)."""
    from copperlint.assembling import Assembler

    cfg.work.mkdir(parents=True, exist_ok=True)
    out = cfg.work / ("assembly-" + board.name)
    t0 = time.monotonic()
    be = MemoryBackend.load(board, cfg.fab or _default_fab(board))
    asm = Assembler(be)
    ops: list[dict[str, Any]] = [] if cfg.seed == 1 else [{"op": "params", "params": {"seed": cfg.seed}}]
    asm.propose(start="proposal", replace=False, ops=ops, expected=None, dry_run=False)
    phases: dict[str, int] = {}
    capped = False
    boxed = False
    stopped = "max_steps"
    for _ in range(MAX_STEPS):
        card = asm.card()
        if card["status"] != "ready":
            stopped = str(card.get("blocked") or card["status"])
            break
        capped = capped or bool(card.get("time_capped"))
        phases[card["phase"]] = phases.get(card["phase"], 0) + 1
        if card["phase"] in ("stage", "floor") and time.monotonic() - t0 > ASSEMBLY_BOX * cfg.time_cap_s:
            boxed = True
            _skip_open_clusters(be)  # one plan write; answering skip per step would prepare each next card
            asm = Assembler(be)
            continue
        res = asm.auto(1)
        if res["stopped"] not in ("max_steps", "done"):
            stopped = str(res["stopped"])
            break
    wall = time.monotonic() - t0
    after = be.report()
    scratch = PlaceConfig(mode="scratch")
    cons = build_constraints(be.static, be.start, be.routing, be.intent, be.facts, scratch)
    out.write_bytes(patch_board(be.raw, be.static, be.start, be.placement).encode("utf-8"))
    s = after["body"]["summary"]
    log = (be.read_plan() or {}).get("progress", {}).get("log", [])
    return {
        "hard_movable": len(split_hard(be.static, cons, after["body"]).movable),
        "hard_total": s["hard"],
        "hard_mm": s["hard_magnitude"],
        "soft": s["soft_cost"],
        "hpwl_mm": hpwl_mm(out),
        "wall_s": round(wall, 2),
        "candidates": 0,
        "time_capped": capped,
        "unplaceable": 0,
        "steps": sum(phases.values()),
        "phases": dict(sorted(phases.items())),
        "commits": be.commits,
        "skipped_steps": sum(1 for e in log if e.get("result") == "skipped"),
        "stopped": stopped,
        "boxed": boxed,
    }


def _skip_open_clusters(be: MemoryBackend) -> None:
    """Mark every cluster still to stage or place skipped (their parts go to fill)."""
    from copperlint.intent.assembly import model

    doc = be.read_plan() or {}
    bodies = (doc.get("progress") or {}).get("bodies") or {}
    for c in doc.get("clusters", []):
        if c.get("status", "todo") in ("todo", "staged"):
            c["status"] = "skipped"
            bodies.pop(c["id"], None)
    be.write_plan(model.normalize(doc, be.static))


def _stub(_board: Path, _cfg: RunCfg) -> dict[str, Any]:
    raise NotImplementedError


ARMS: Final[dict[str, Arm]] = {
    a.name: a
    for a in (
        Arm("scratch", None, _scratch),
        Arm("assembly", None, _assembly),
        Arm("assembly-llm", "staged assembly runner not merged yet; needs an LLM endpoint", _stub, llm=True),
    )
}
