"""Re-place a human board: shuffle it, run the placer in scratch mode, compare the lint key with the human's.

Public boards only (the committed fixtures or the fetched corpus listed in ``fixtures/manifest.toml``).
Holdout boards run only with ``--holdout``. Routing is stripped (the placer works on poses). Connectors at the
board edge are anchored at their human pose and mechanical parts stay put; every other part keeps its side.
Reports the median and spread over the seeds, never the best of them. Raw lines go to a JSONL file.

    py -m uv run python bench/solver/replace_human.py --out bench/results/local/replace.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import subprocess
import sys
import time
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import nm_to_mm
from copperlint.pipeline import (
    ROOT,
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _load_text_and_board,  # pyright: ignore[reportPrivateUsage]
    default_ruleset,
    load_fab,
)
from copperlint.rules.engine import lint
from copperlint.solver.place import PlaceConfig, place
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.geom import outline_box

COMMITTED = [
    "fixtures/boards/n0183to2k/n0183to2k.kicad_pcb",
    "fixtures/boards/i2c-moisture-sensor/i2c-moist-sensor.kicad_pcb",
    "fixtures/boards/hasp-switchplate/HASwitchPlate.kicad_pcb",
]
EDGE_NM = 3_000_000
SEEDS = (1, 2, 3, 4, 5)


def holdout_names() -> set[str]:
    data = tomllib.loads((ROOT / "fixtures" / "manifest.toml").read_text(encoding="utf-8"))
    return {str(b["name"]) for b in data.get("board", []) if b.get("holdout")}


def experiment_intent(
    static: BoardStatic, pl: Placement, facts: Mapping[str, Any], outline_nm: tuple[int, int, int, int]
) -> dict[str, Any]:
    """Anchors for connectors that sit at the board edge, at their human pose (KiCad coordinates)."""
    ox, oy = static.origin
    index = static.index
    anchors: list[dict[str, Any]] = []
    x0, y0, x1, y1 = outline_nm
    for c in facts.get("connectors", ()):
        row = index.get(str(c["component"]["id"]))
        if row is None:
            continue
        xs, ys = [], []
        for poly in static.footprints[row].courtyard_mount:
            xs += poly.pts[:, 0].tolist()
            ys += poly.pts[:, 1].tolist()
        near = False
        if xs:
            cx, cy = int(pl.x[row]), int(pl.y[row])
            near = (
                min(cx + min(xs) - x0, x1 - (cx + max(xs)), cy + min(ys) - y0, y1 - (cy + max(ys))) <= EDGE_NM
            )
        if c.get("edge_candidate") or near:
            anchors.append(
                {
                    "id": f"edge-{static.footprints[row].ref}",
                    "provenance": {"by": "auto"},
                    "status": "approved",
                    "component": static.footprints[row].ref,
                    "at_mm": [nm_to_mm(int(pl.x[row]) + ox), nm_to_mm(int(pl.y[row]) + oy)],
                    "rot_deg": int(pl.rot[row]) / 1000,
                    "side": "bottom" if int(pl.side[row]) else "top",
                }
            )
    return {"schema": "copperlint/intent@0", "attestations": [], "anchors": anchors}


def shuffle(
    static: BoardStatic,
    pl: Placement,
    movable: Sequence[int],
    variant: str,
    seed: int,
    rot_sets: Sequence[Sequence[int]],
) -> Placement:
    x, y, rot = pl.x.copy(), pl.y.copy(), pl.rot.copy()
    x0, y0, x1, y1 = outline_box(pl.outline)
    rng = random.Random(seed)
    if variant == "offboard":
        cursor = y0
        for r in movable:  # key order, stacked in a column right of the outline, 1 mm apart
            polys = static.footprints[r].courtyard_mount
            h = max((int(p.pts[:, 1].max() - p.pts[:, 1].min()) for p in polys), default=1_000_000)
            w = max((int(p.pts[:, 0].max()) for p in polys), default=1_000_000)
            x[r], y[r] = x1 + 5_000_000 + w, cursor + h // 2
            cursor += h + 1_000_000
    else:
        n = len(movable)
        side = max(1, int(n**0.5 + 0.999))
        pts = [(i, j) for i in range(side) for j in range(side)]
        rng.shuffle(pts)
        for r, (i, j) in zip(movable, pts, strict=False):
            x[r] = x0 + (x1 - x0) * (2 * i + 1) // (2 * side)
            y[r] = y0 + (y1 - y0) * (2 * j + 1) // (2 * side)
            rot[r] = rng.choice(list(rot_sets[r]))
    return Placement(x=x, y=y, rot=rot, side=pl.side, locked=pl.locked, outline=pl.outline)


def summary(body: Mapping[str, Any]) -> dict[str, Any]:
    s = body["summary"]
    return {
        "hard": s["hard"],
        "hard_mag": s["hard_magnitude"],
        "soft": s["soft_cost"],
        "by_rule": s["by_rule"],
    }


def run_board(path: Path, out: Any, anneal_too: bool, budget: int) -> None:
    text, read = _load_text_and_board(path)
    static, human = read.static, read.placement
    rt = Routing()  # routing stripped
    facts_provider = _board_provider(text, read, None)
    layers = len(static.stackup.copper_layers)
    fab = load_fab("jlcpcb_4l_standard" if layers >= 4 else "jlcpcb_2l_standard")
    rs = default_ruleset()
    outline = outline_box(human.outline)
    facts = facts_provider(static, human, rt, {})
    intent = experiment_intent(static, human, facts, outline)
    facts = facts_provider(static, human, rt, intent)
    base_cfg = PlaceConfig(mode="scratch")
    cons = build_constraints(static, human, rt, intent, facts, base_cfg)
    movable = [i for i in range(len(static.footprints)) if not cons.frozen(i)]
    ref = summary(lint(static, human, rt, intent, fab, rs, facts=facts)["body"])
    print(
        f"\n== {path.name}: {len(static.footprints)} parts, {len(movable)} movable, "
        f"{len(intent['anchors'])} anchored; human HARD {ref['hard']} SOFT {ref['soft']}"
    )
    out.write(json.dumps({"kind": "human", "board": path.name, "n": len(static.footprints), **ref}) + "\n")
    for variant in ("offboard", "inside"):
        for mode_name, anneal in (("greedy", False), *((("anneal", True),) if anneal_too else ())):
            rows: list[dict[str, Any]] = []
            for seed in SEEDS:
                start = shuffle(static, human, movable, variant, seed, cons.rot_sets)
                t0 = time.monotonic()
                res = place(
                    static,
                    start,
                    rt,
                    intent,
                    fab,
                    rs,
                    facts,
                    PlaceConfig(mode="scratch", seed=seed, anneal=anneal, max_candidates=budget),
                    clock=time.monotonic,
                )
                wall = time.monotonic() - t0
                s = summary(lint(static, res.placement, rt, intent, fab, rs, facts=facts)["body"])
                rows.append(
                    {
                        **s,
                        "wall": wall,
                        "cand": res.recorder.total_candidates,
                        "unplaceable": len(res.unplaceable),
                    }
                )
                out.write(
                    json.dumps(
                        {
                            "kind": "run",
                            "board": path.name,
                            "variant": variant,
                            "mode": mode_name,
                            "seed": seed,
                            **rows[-1],
                            "git": git_head(),
                        }
                    )
                    + "\n"
                )
                out.flush()
            softs = sorted(r["soft"] for r in rows)
            med = statistics.median(softs)
            ratios = {
                k: round(
                    statistics.median(
                        r["by_rule"].get(k, {}).get("cost", r["by_rule"].get(k, {}).get("magnitude", 0))
                        for r in rows
                    )
                    / max(1e-9, v.get("cost", v.get("magnitude", 0)) or 1e-9),
                    2,
                )
                for k, v in ref["by_rule"].items()
                if v.get("cost", v.get("magnitude", 0))
            }
            print(
                f"{variant:8s} {mode_name:6s} HARD0 {sum(r['hard'] == 0 for r in rows)}/{len(rows)}  "
                f"SOFT median {med:.1f} [{softs[0]:.1f}..{softs[-1]:.1f}] vs human {ref['soft']:.1f}  "
                f"wall median {statistics.median(r['wall'] for r in rows):.1f}s  "
                f"cand median {int(statistics.median(r['cand'] for r in rows))}  "
                f"unplaceable {max(r['unplaceable'] for r in rows)}"
            )
            print("         ratio solver/human by rule:", ratios)


def git_head() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True, cwd=ROOT
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("boards", nargs="*", type=Path, help="board files (default: the committed fixtures)")
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "local" / "replace_human.jsonl")
    ap.add_argument("--anneal", action="store_true", help="also run the annealing variant")
    ap.add_argument("--budget", type=int, default=60_000, help="candidate evaluations per run")
    ap.add_argument("--holdout", action="store_true", help="allow boards whose manifest entry is holdout")
    ns = ap.parse_args(argv)
    boards = ns.boards or [ROOT / p for p in COMMITTED]
    skip = set() if ns.holdout else holdout_names()
    ns.out.parent.mkdir(parents=True, exist_ok=True)
    with ns.out.open("a", encoding="utf-8") as out:
        for b in boards:
            if b.stem in skip or b.parent.name in skip:
                print(f"skipping holdout board {b.name} (use --holdout)")
                continue
            run_board(b, out, ns.anneal, ns.budget)
    return 0


if __name__ == "__main__":
    sys.exit(main())
