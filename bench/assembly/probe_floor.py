"""Floor probe: run the assembler's steps over a board and report how the floor steps place each group.

    uv run --no-sync python -m bench.assembly.probe_floor BOARD [--intent PLAN.yaml] [--out report.json]
                                                          [--no-prepare] [--no-history] [--fab NAME]

The board is prepared like the assembly bench's (every movable part beside the outline, copper removed) unless
``--no-prepare``; the assembler then runs its default policy (``Assembler.auto``, one step at a time) over an
in-memory backend, so the board file is never written. ``--intent`` is an intent file (the board's plan in
the sense of design intent); without it the default intent holds.

Per group (one cluster of the proposed assembly plan, its own members) the report gives, at the start and at
the end of the run:

* ``hull_off_share``: the share of the convex hull around the members' courtyards that lies outside the
  outline (grid sampled, deterministic);
* ``spread``: that hull's area over the sum of the members' courtyard areas, as PLACE-SPREAD measures a
  board; the board's own figure (``place_spread``) is the rule's finding, hull area over its limit;
* ``hpwl_mm`` of the nets that touch the group, and its change;
* ``outer``: members whose centre lies in the outer third of the outline's box (the larger of the two
  normalised offsets from the box centre exceeds 2/3).

Per floor step it gives the candidate count, the rank (position among the candidates shown) of the one the
policy chose, and the group's hull off-board share after the step. One summary line goes to the bench history
(``bench/results/local/history.jsonl``) with ``hard_movable`` and ``soft`` from the run's final lint report.
Boards of the local corpus may be probed; nothing the probe reads is copied into committed files.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import numpy as np

from copperlint.assembling import Assembler
from copperlint.core.geometry import pad_center_on_board
from copperlint.core.model import BoardStatic, Placement, Polygon
from copperlint.core.units import nm_to_mm
from copperlint.pipeline import default_ruleset, load_intent
from copperlint.rules.builtin._extent import cover, cover_area
from copperlint.rules.builtin._soft_common import convex_hull, poses
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.classify import split_hard
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.geom import outline_box
from copperlint.tools import bench_history
from copperlint.tools.bench_prepare import prepare_board

from .arms import _default_fab  # pyright: ignore[reportPrivateUsage]
from .memory import MemoryBackend

MAX_STEPS: Final = 2000
GRID: Final = 48
"""Sample points per axis of the hull's box for the off-board share."""
OUTER_NORM: Final = 2.0 / 3.0
NOTE: Final = "floor probe (bench/assembly/probe_floor.py)"


# -- geometry ---------------------------------------------------------------------------------------------


def _inside_ring(px: np.ndarray, py: np.ndarray, ring: Polygon) -> np.ndarray:
    """Even-odd point-in-polygon of the sample points against one ring."""
    pts = ring.pts.astype(np.float64)
    out = np.zeros(px.shape, dtype=bool)
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i - 1]
        x1, y1 = pts[i]
        if y0 == y1:
            continue
        cross = ((y0 > py) != (y1 > py)) & (px < (x1 - x0) * (py - y0) / (y1 - y0) + x0)
        out ^= cross
    return out


def _on_board(px: np.ndarray, py: np.ndarray, pl: Placement) -> np.ndarray:
    inside = _inside_ring(px, py, pl.outline.outer)
    for hole in pl.outline.holes:
        inside &= ~_inside_ring(px, py, hole)
    return inside


def group_hull(static: BoardStatic, pl: Placement, rows: Sequence[int]) -> tuple[list[tuple[int, int]], int]:
    """Convex hull around the courtyards of ``rows`` and the sum of their courtyard areas (nm2)."""
    pose = poses(pl)
    pts: list[tuple[int, int]] = []
    base = 0
    for r in rows:
        fp = static.footprints[r]
        base += cover_area(fp)
        pts += [(int(a), int(b)) for p in cover(fp, pose[r]) for a, b in p.pts.tolist()]
    return convex_hull(pts), base


def hull_area(hull: Sequence[tuple[int, int]]) -> int:
    if len(hull) < 3:
        return 0
    twice = sum(hull[i - 1][0] * hull[i][1] - hull[i][0] * hull[i - 1][1] for i in range(len(hull)))
    return abs(twice) // 2


def off_share(hull: Sequence[tuple[int, int]], pl: Placement) -> float | None:
    """Share of the hull's area outside the outline (``None`` for a hull without area)."""
    if len(hull) < 3:
        return None
    h = np.array(hull, dtype=np.float64)
    gx = np.linspace(h[:, 0].min(), h[:, 0].max(), GRID)
    gy = np.linspace(h[:, 1].min(), h[:, 1].max(), GRID)
    px, py = np.meshgrid(gx, gy)
    px, py = px.ravel(), py.ravel()
    in_hull = np.ones(px.shape, dtype=bool)
    for i in range(len(h)):  # counter-clockwise hull: inside is left of every edge
        (ax, ay), (bx, by) = h[i - 1], h[i]
        in_hull &= (bx - ax) * (py - ay) - (by - ay) * (px - ax) >= 0
    n = int(in_hull.sum())
    if n == 0:
        return None
    return round(float((in_hull & ~_on_board(px, py, pl)).sum()) / n, 4)


def outer_count(static: BoardStatic, pl: Placement, rows: Sequence[int]) -> int:
    """Members whose origin lies in the outer third of the outline's box."""
    x0, y0, x1, y1 = outline_box(pl.outline)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    hw, hh = max((x1 - x0) / 2, 1.0), max((y1 - y0) / 2, 1.0)
    n = 0
    for r in rows:
        if max(abs(int(pl.x[r]) - cx) / hw, abs(int(pl.y[r]) - cy) / hh) > OUTER_NORM:
            n += 1
    return n


def hpwl_nm(static: BoardStatic, pl: Placement, nets: set[str] | None = None) -> int:
    """Half perimeter wire length over the nets (all signal nets when ``None``), plane nets left out."""
    planes = {n.name for n in static.nets if n.plane_net}
    pts: dict[str, list[tuple[int, int]]] = {}
    for i, fp in enumerate(static.footprints):
        for pad in fp.pads:
            net = pad.net
            if net is None or net in planes or (nets is not None and net not in nets):
                continue
            c = pad_center_on_board(pad, int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]), int(pl.side[i]))
            pts.setdefault(net, []).append((int(c[0]), int(c[1])))
    total = 0
    for p in pts.values():
        if len(p) > 1:
            xs, ys = [q[0] for q in p], [q[1] for q in p]
            total += max(xs) - min(xs) + max(ys) - min(ys)
    return total


# -- per group ---------------------------------------------------------------------------------------------


def group_metrics(static: BoardStatic, pl: Placement, rows: Sequence[int], nets: set[str]) -> dict[str, Any]:
    hull, base = group_hull(static, pl, rows)
    area = hull_area(hull)
    return {
        "hull_off_share": off_share(hull, pl),
        "spread": round(area / base, 3) if base > 0 and area > 0 else None,
        "hpwl_mm": round(nm_to_mm(hpwl_nm(static, pl, nets)), 3),
        "outer": outer_count(static, pl, rows),
    }


def _nets_of(static: BoardStatic, rows: Sequence[int]) -> set[str]:
    return {p.net for r in rows for p in static.footprints[r].pads if p.net is not None}


def first_free_rank(candidates: Sequence[Mapping[str, Any]]) -> int | None:
    """Position of the candidate the default policy takes (the first with no new HARD finding and no rise
    of the HARD count), ``None`` when it takes none."""
    for pos, c in enumerate(candidates):
        if int(c.get("new_hard", 0)) == 0 and int(c["d"]["hard"]) <= 0:
            return pos
    return None


def board_spread(report: Mapping[str, Any]) -> float | None:
    """The PLACE-SPREAD finding's hull area over its limit (the limit is ``max_spread_ratio`` times the
    courtyard area; above 1 is a finding) in a lint report body; ``None`` when the rule has no finding."""
    for v in report["body"]["violations"]:
        if v["rule"] == "PLACE-SPREAD" and v.get("measured") is not None and v.get("limit"):
            return round(float(v["measured"]) / float(v["limit"]), 3)
    return None


# -- the run ------------------------------------------------------------------------------------------------


def probe(
    board: Path, *, intent: Path | None, fab: str | None, prepare: bool, work: Path
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run the assembler over ``board`` and return the probe report and the history run record."""
    path = prepare_board(board, work / "prepared").path if prepare else board
    be = MemoryBackend.load(path, fab or _default_fab(path), load_intent(intent) if intent else None)
    static = be.static
    asm = Assembler(be)
    _, plan_rows, _ = asm.proposal()
    groups = [r for r in plan_rows if r["own"] > 0]
    rows_of = {g["id"]: [static.index[k] for k in g["member_ids"] if k in static.index] for g in groups}
    nets_of = {gid: _nets_of(static, rows) for gid, rows in rows_of.items()}
    before = {gid: group_metrics(static, be.placement, rows, nets_of[gid]) for gid, rows in rows_of.items()}
    hpwl_start = hpwl_nm(static, be.placement)
    asm.propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)

    steps: list[dict[str, Any]] = []
    t0 = time.monotonic()
    stopped = "max_steps"
    for _ in range(MAX_STEPS):
        card = asm.card()
        if card["status"] != "ready":
            stopped = str(card.get("blocked") or card["status"])
            break
        rec: dict[str, Any] | None = None
        if card["phase"] == "floor":
            cands = card.get("candidates") or []
            rec = {
                "step": card["step_id"],
                "cluster": (card.get("cluster") or {}).get("id"),
                "attempt": card.get("attempt"),
                "candidates": len(cands),
                "rank": first_free_rank(cands),
            }
            rec["soft_delta"] = None if rec["rank"] is None else cands[rec["rank"]]["d"]["soft"]
        res = asm.auto(1)
        if rec is not None:
            cid = str(rec["cluster"]) if rec["cluster"] is not None else ""
            if cid in rows_of:
                rec["hull_off_share_after"] = group_metrics(static, be.placement, rows_of[cid], nets_of[cid])[
                    "hull_off_share"
                ]
            rec["result"] = (
                "committed" if res["committed"] else "skipped" if res["skipped"] else "rolled_back"
            )
            steps.append(rec)
        if res["stopped"] not in ("max_steps", "done"):
            stopped = str(res["stopped"])
            break
    wall = time.monotonic() - t0

    final = be.report()
    body = final["body"]
    cons = build_constraints(
        be.static, be.start, be.routing, be.intent, be.facts, PlaceConfig(mode="scratch")
    )
    hard_movable = len(split_hard(static, cons, body).movable)
    soft = float(body["summary"]["soft_cost"])
    out_groups = []
    for g in groups:
        rows = rows_of[g["id"]]
        after = group_metrics(static, be.placement, rows, nets_of[g["id"]])
        b = before[g["id"]]
        hp = None if not b["hpwl_mm"] else round(after["hpwl_mm"] / b["hpwl_mm"] - 1.0, 3)
        out_groups.append(
            {
                "id": g["id"],
                "members": len(rows),
                "before": b,
                "after": after,
                "hpwl_change": hp,
            }
        )
    hpwl_end = hpwl_nm(static, be.placement)
    report = {
        "board": board.name,
        "stopped": stopped,
        "parts": len(static.footprints),
        "groups": out_groups,
        "floor_steps": steps,
        "board_hpwl_mm": [round(nm_to_mm(hpwl_start), 3), round(nm_to_mm(hpwl_end), 3)],
        "place_spread": board_spread(final),
        "hard_movable": hard_movable,
        "soft": round(soft, 3),
    }
    run = {
        "board": board.stem,
        "variant": "floor-probe" + ("" if intent is None else "-intent"),
        "mode": "assembly",
        "seed": 1,
        "hard_movable": hard_movable,
        "hard_lint": int(body["summary"]["hard"]),
        "soft": round(soft, 3),
        "wall_s": round(wall, 2),
        "source": "floor-probe",
        "floor_steps": len(steps),
        "floor_skipped": sum(1 for s in steps if s["result"] == "skipped"),
        "hull_off_share_max": max((g["after"]["hull_off_share"] or 0.0 for g in out_groups), default=0.0),
        "outer_after": sum(int(g["after"]["outer"]) for g in out_groups),
        "place_spread": report["place_spread"],
    }
    return report, run


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board", type=Path)
    ap.add_argument("--intent", type=Path, help="intent file (the board's plan); default intent without")
    ap.add_argument("--fab", default=None)
    ap.add_argument("--no-prepare", action="store_true", help="run on the board as it stands")
    ap.add_argument("--out", type=Path, help="write the full report here (JSON)")
    ap.add_argument("--history", type=Path, default=bench_history.DEFAULT_PATH)
    ap.add_argument("--no-history", action="store_true")
    ns = ap.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="copperlint-floor-probe-") as tmp:
        report, run = probe(ns.board, intent=ns.intent, fab=ns.fab, prepare=not ns.no_prepare, work=Path(tmp))
    text = json.dumps(report, indent=1, sort_keys=True)
    if ns.out:
        ns.out.parent.mkdir(parents=True, exist_ok=True)
        ns.out.write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    if not ns.no_history:
        entry = bench_history.make_entry(
            run, prov=bench_history.provenance(default_ruleset().version), note=NOTE
        )
        bench_history.append(ns.history, [entry])
        print(f"appended 1 line to {ns.history}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
