"""Arm registry. An arm runs one prepared board and returns a metrics row; stubs skip with a reason.

``assembly`` runs the staged assembly with the default policy over an in-memory backend (``memory.py``) and
returns the scratch row (``hard_movable``, ``hard_mm``, ``soft``, ``hpwl_mm``, ``wall_s``, ``candidates``,
``time_capped``) plus the step counts. To plug in ``assembly-llm``: return the same row and ``llm`` with
``requests``, ``tokens_in``, ``tokens_out``, ``invalid``, and drop the ``skip``.
"""

from __future__ import annotations

import math
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from copperlint.core.geometry import pad_box_on_board, pad_center_on_board
from copperlint.core.units import nm_to_mm
from copperlint.io.kicad_file.writer import patch_board
from copperlint.pipeline import _load_text_and_board  # pyright: ignore[reportPrivateUsage]
from copperlint.placing import place_board
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.classify import split_hard
from copperlint.solver.place.constraints import build_constraints

from .memory import MemoryBackend

MAX_STEPS: Final = 2000
ASSEMBLY_BOX_S: Final = 7200.0
"""The assembly arm's wall-clock safety box, seconds: past it the remaining stage and floor steps are skipped
(their parts go to fill), then fill and refine run as usual. Every step ends on its work budget long before on
a board of the bench's buckets, so a row is reproducible; a row the box cut says ``boxed`` (and
``time_capped``) and is not."""
SCRATCH_SAFETY_S: Final = 3600.0
"""The scratch arm's wall-clock safety stop, seconds: its placer stops on ``RunCfg.max_candidates`` (a work
budget) or when it converges, so a row is the same on every run but for ``wall_s``; a row this stop cut says
``time_capped`` and is not reproducible."""


@dataclass(frozen=True, slots=True)
class RunCfg:
    work: Path
    """Scratch folder for the arm's output copy and result file."""
    seed: int = 1
    time_cap_s: float | None = None
    """The scratch arm's wall-clock cap, seconds, for speed (``--time-cap``): a row it cuts says
    ``time_capped`` and is not reproducible. None: the arm stops on ``max_candidates``, ``SCRATCH_SAFETY_S``
    behind it."""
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


def _stats(vals: Sequence[float]) -> dict[str, float | int | None]:
    if not vals:
        return {"n": 0, "mean": None, "max": None}
    return {"n": len(vals), "mean": round(statistics.fmean(vals), 3), "max": round(max(vals), 3)}


def plan_clusters(board: Path, fab: str | None = None) -> list[dict[str, Any]]:
    """The proposed plan's clusters (``id``, ``members`` refs, ``member_ids``) for ``board`` as it is now."""
    from copperlint.assembling import Assembler

    _, rows, _ = Assembler(MemoryBackend.load(board, fab or _default_fab(board))).proposal()
    return [{"id": r["id"], "members": r["members"], "member_ids": r["member_ids"]} for r in rows]


def quality(
    board: Path,
    clusters: Sequence[Mapping[str, Any]],
    fab: str | None = None,
    intent: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Placement quality of the board file ``board`` (a written copy): the lint report's SOFT total and per
    rule, PROX-DECAP / PROX-GROUP / PROX-CRIT finding values, the distance from each decap candidate to the
    nearest pad it serves, and the pad bounding box area of each of ``clusters`` (rows with ``member_ids``).
    Passing the same ``clusters`` for every arm measures them on the same groups."""
    be = MemoryBackend.load(board, fab or _default_fab(board), intent)
    body = be.report()["body"]
    by_rule = body["summary"]["by_rule"]
    per_rule = {k: round(float(v["cost"]), 3) for k, v in sorted(by_rule.items()) if v.get("cost")}
    found: dict[str, list[float]] = {"PROX-DECAP": [], "PROX-GROUP": [], "PROX-CRIT": []}
    for v in body["violations"]:
        if v["rule"] in found and v.get("measured") is not None:
            found[v["rule"]].append(float(v["measured"]))
    static, pl = be.static, be.placement

    def pad_xy(i: int, pad: Any) -> tuple[int, int]:
        c = pad_center_on_board(pad, int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]), int(pl.side[i]))
        return int(c[0]), int(c[1])

    dists: list[float] = []
    for cand in be.facts["decap_candidates"]:
        ci = static.index.get(cand["component"]["id"])
        if ci is None:
            continue
        best: float | None = None
        for pin in cand["pins"]:
            ii = static.index.get(pin["id"])
            ipad = (
                None
                if ii is None
                else next((p for p in static.footprints[ii].pads if p.number == pin["pad"]), None)
            )
            if ii is None or ipad is None or ipad.net is None:
                continue
            ip = pad_xy(ii, ipad)
            for cpad in static.footprints[ci].pads:
                if cpad.net == ipad.net:
                    cp = pad_xy(ci, cpad)
                    d = math.hypot(ip[0] - cp[0], ip[1] - cp[1]) / 1e6
                    best = d if best is None else min(best, d)
        if best is not None:
            dists.append(best)
    areas: list[float] = []
    for c in clusters:
        xs: list[int] = []
        ys: list[int] = []
        for key in c["member_ids"]:
            i = static.index.get(key)
            if i is None:
                continue
            fp = static.footprints[i]
            pts = [
                pt
                for pad in fp.pads
                for pt in pad_box_on_board(
                    pad, int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]), int(pl.side[i])
                ).pts
            ] or [(int(pl.x[i]), int(pl.y[i]))]
            xs += [int(p[0]) for p in pts]
            ys += [int(p[1]) for p in pts]
        if xs:
            areas.append(nm_to_mm(max(xs) - min(xs)) * nm_to_mm(max(ys) - min(ys)))
    return {
        "soft_total": round(float(body["summary"]["soft_cost"]), 3),
        "soft_by_rule": per_rule,
        "decap_finding_mm": _stats(found["PROX-DECAP"]),
        "decap_pad_mm": _stats(dists),
        "group_spread": _stats(found["PROX-GROUP"]),
        "crit_spread": _stats(found["PROX-CRIT"]),
        "clusters": len(areas),
        "cluster_area_total_mm2": round(sum(areas), 1),
        "cluster_area_median_mm2": round(statistics.median(areas), 1) if areas else None,
    }


def _default_fab(board: Path) -> str:
    _, read = _load_text_and_board(board)
    return "jlcpcb_4l_standard" if len(read.static.stackup.copper_layers) >= 4 else "jlcpcb_2l_standard"


def _scratch(board: Path, cfg: RunCfg) -> dict[str, Any]:
    """The whole-board placer in scratch mode. It stops on ``cfg.max_candidates`` (or converges), so the row
    depends only on the board and the seed; the wall clock stops it only at ``cfg.time_cap_s`` when one is
    given (for speed), else at ``SCRATCH_SAFETY_S``, and a row either cut is flagged ``time_capped``."""
    cfg.work.mkdir(parents=True, exist_ok=True)
    out = cfg.work / ("scratch-" + board.name)
    fab = cfg.fab or _default_fab(board)
    cap = cfg.time_cap_s if cfg.time_cap_s is not None else SCRATCH_SAFETY_S
    pc = PlaceConfig(mode="scratch", seed=cfg.seed, max_candidates=cfg.max_candidates, time_cap_s=cap)
    t0 = time.monotonic()
    oc = place_board(board, out, fab=fab, config=pc, overwrite_copy=True)
    wall = time.monotonic() - t0
    b = oc.result["body"]
    s = b["score_after"]
    # the run's own flag too: a cut can end a stage that reports another stop (the old 120 s cap cut a medium
    # board so, unflagged)
    cut = not b.get("deterministic", True) or any(st["stopped"] == "time_cap" for st in b["stages"])
    return {
        "hard_movable": len(b["hard_split"]["after"]["movable"]),
        "hard_total": s["hard"],
        "hard_mm": s["hard_magnitude"],
        "soft": s["soft_cost"],
        "hpwl_mm": hpwl_mm(out),
        "wall_s": round(wall, 2),
        "candidates": sum(int(st["candidates"]) for st in b["stages"]),
        "time_capped": cut,
        "unplaceable": len(b["unplaceable"]),
        "quality": quality(out, plan_clusters(board, fab), fab),
    }


def _assembly(board: Path, cfg: RunCfg) -> dict[str, Any]:
    """The staged assembly run with the default policy (plan proposal, review skipped, ``auto`` to the end).
    Every step stops on the plan's work budgets (default parameters), so the row depends only on the board and
    the seed; the runner's wall-clock safety stops, and the arm's ``ASSEMBLY_BOX_S`` over the whole run (then
    the clusters left are skipped, flagged ``boxed``), only cut a run gone astray and flag the row
    ``time_capped``. ``cfg.time_cap_s`` is the scratch arm's only."""
    from copperlint.assembling import Assembler

    cfg.work.mkdir(parents=True, exist_ok=True)
    out = cfg.work / ("assembly-" + board.name)
    t0 = time.monotonic()
    be_fab = cfg.fab or _default_fab(board)
    be = MemoryBackend.load(board, be_fab)
    asm = Assembler(be)
    ref_clusters = plan_clusters(board, be_fab)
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
        if card["phase"] in ("stage", "floor") and time.monotonic() - t0 > ASSEMBLY_BOX_S:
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
        "time_capped": capped or boxed,
        "unplaceable": 0,
        "steps": sum(phases.values()),
        "phases": dict(sorted(phases.items())),
        "commits": be.commits,
        "skipped_steps": sum(1 for e in log if e.get("result") == "skipped"),
        "stopped": stopped,
        "boxed": boxed,
        "quality": quality(out, ref_clusters, be_fab),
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
