"""Compare three placement arms on the committed boards and on stripped copies of them.

Arms: ``solver`` (the deterministic placer alone), ``llm`` (the bounded agent loop alone) and ``hybrid`` (the
placer first, then the loop). Per run it records the score key before and after, applied steps, turns, tokens
and wall time as JSON lines in ``bench/results/local/`` (git-ignored), and prints a table.

The default provider is ``none``: the loop always picks fix 0, so everything runs offline and the llm arm is
the baseline a real model has to beat. A real model needs explicit flags and sends board data to that endpoint
only (committed public boards only; anything under a ``private`` folder is refused):

    py -m uv run python scripts/bench_placer_arms.py
    py -m uv run python scripts/bench_placer_arms.py --provider openai --model qwen2.5:14b-instruct

A stripped copy is the board with some small parts moved off the outline, so the arms have work to do.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from copperlint.io.kicad_file.writer import apply_poses, file_poses  # noqa: E402
from copperlint.pipeline import _load_text_and_board  # type: ignore[attr-defined]  # noqa: E402
from copperlint.placing import place_board  # noqa: E402
from copperlint.solver.place import PlaceConfig  # noqa: E402

BOARDS = [
    "fixtures/boards/n0183to2k/n0183to2k.kicad_pcb",
    "fixtures/boards/i2c-moisture-sensor/i2c-moist-sensor.kicad_pcb",
    "fixtures/boards/hasp-switchplate/HASwitchPlate.kicad_pcb",
]
ARMS = ("solver", "llm", "hybrid")
OUT = ROOT / "bench" / "results" / "local" / "placer_arms.jsonl"
MM = 1_000_000


def strip_board(src: Path, dst: Path, count: int) -> list[str]:
    """Write ``dst``: ``src`` with the first ``count`` small parts (C, R, L) stacked in a column to the right
    of everything. Returns their references."""
    text, read = _load_text_and_board(src)
    poses = file_poses(text)
    parts = [f for f in read.static.footprints if f.ref[:1] in "CRL" and f.fp_uuid in poses][:count]
    x0 = max(p.x for p in poses.values()) + 30 * MM
    y0 = min(p.y for p in poses.values())
    moved = {f.fp_uuid: (x0, y0 + i * 3 * MM, poses[f.fp_uuid].rot) for i, f in enumerate(parts)}
    dst.write_text(apply_poses(text, moved), encoding="utf-8")
    return [f.ref for f in parts]


def _is_private(p: Path) -> bool:
    return "private" in p.resolve().parts


def run_solver(board: Path, work: Path, mode: str, seed: int, budget: int) -> dict[str, Any]:
    t0 = time.monotonic()
    out = place_board(
        board,
        work / "solver.kicad_pcb",
        config=PlaceConfig(mode=mode, seed=seed, max_candidates=budget),  # type: ignore[arg-type]
        result_path=work / "solver.place.json",
        overwrite_copy=True,
    )
    body = out.result["body"]
    return {
        "score_before": body["score_before"],
        "score_after": body["score_after"],
        "steps": len(body["moved"]),
        "turns": 0,
        "tokens": 0,
        "wall_s": round(time.monotonic() - t0, 3),
        "stop_reason": "solver_done",
    }


def run_agent(
    board: Path, work: Path, arm: str, env: dict[str, str], ns: argparse.Namespace
) -> dict[str, Any]:
    result = work / f"{arm}.result.json"
    cmd = [
        sys.executable, "-m", "copperlint", "agent-place", str(board), "-o", str(work / f"{arm}.kicad_pcb"),
        "--result", str(result), "--overwrite-copy", "--provider", ns.provider,
        "--max-turns", str(ns.max_turns), "--max-tokens", str(ns.max_tokens), "--wall-s", str(ns.wall_s),
    ]  # fmt: skip
    for flag, val in (("--model", ns.model), ("--endpoint", ns.endpoint), ("--api-key-env", ns.api_key_env)):
        if val:
            cmd += [flag, val]
    if arm == "hybrid":
        cmd += [
            "--hybrid",
            "--place-mode",
            ns.place_mode,
            "--seed",
            str(ns.seed),
            "--place-budget",
            str(ns.budget),
        ]
    t0 = time.monotonic()
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, cwd=ROOT)
    wall = time.monotonic() - t0
    if not result.exists():
        return {"error": (proc.stderr or proc.stdout).strip()[-300:], "wall_s": round(wall, 3)}
    doc = json.loads(result.read_text(encoding="utf-8"))
    solver = doc.get("solver", {})
    return {
        "score_before": solver.get("score_before", doc["score_start"]),
        "score_after": doc["score_end"],
        "steps": doc["steps_applied"] + solver.get("moved", 0),
        "turns": doc["turns"],
        "tokens": doc["tokens"],
        "wall_s": round(wall, 3),
        "stop_reason": doc["stop_reason"],
        "error": doc.get("error", ""),
    }


def table(rows: Sequence[dict[str, Any]]) -> str:
    head = (
        f"{'board':<22}{'variant':<10}{'arm':<8}{'HARD':>11}{'SOFT':>20}"
        f"{'steps':>6}{'turns':>6}{'tokens':>8}{'wall s':>8}  stop"
    )
    lines = [head]
    for r in rows:
        if "error" in r and "score_after" not in r:
            lines.append(f"{r['board']:<22}{r['variant']:<10}{r['arm']:<8}  error: {r['error'][:80]}")
            continue
        a, b = r["score_before"], r["score_after"]
        lines.append(
            f"{r['board']:<22}{r['variant']:<10}{r['arm']:<8}"
            f"{a['hard']:>5} ->{b['hard']:>3}{a['soft_cost']:>10.1f} ->{b['soft_cost']:>7.1f}"
            f"{r['steps']:>6}{r['turns']:>6}{r['tokens']:>8}{r['wall_s']:>8.1f}  {r.get('stop_reason', '')}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("boards", nargs="*", type=Path, help="board files (default: the committed fixtures)")
    ap.add_argument("--arms", default=",".join(ARMS), help="comma separated: solver, llm, hybrid")
    ap.add_argument("--variants", default="committed,stripped", help="comma separated: committed, stripped")
    ap.add_argument("--strip-count", type=int, default=8, help="parts moved off the board in a stripped copy")
    ap.add_argument("--out", type=Path, default=OUT, help="JSON lines file (git-ignored folder)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--budget", type=int, default=20_000, help="placer candidate budget")
    ap.add_argument("--place-mode", default="scratch", choices=("improve", "readjust", "scratch"))
    ap.add_argument("--provider", default="none", choices=("none", "openai", "anthropic"))
    ap.add_argument("--model")
    ap.add_argument("--endpoint")
    ap.add_argument("--api-key-env", metavar="NAME")
    ap.add_argument("--max-turns", type=int, default=20)
    ap.add_argument("--max-tokens", type=int, default=60_000)
    ap.add_argument("--wall-s", type=float, default=600.0)
    ns = ap.parse_args(argv)
    boards = ns.boards or [ROOT / b for b in BOARDS]
    for b in boards:
        if _is_private(b):
            print(f"refusing {b}: boards in a private folder are never benchmarked here", file=sys.stderr)
            return 2
    arms = [a for a in ns.arms.split(",") if a]
    variants = [v for v in ns.variants.split(",") if v]
    if ns.provider != "none":
        print(f"provider {ns.provider}: board data goes to the endpoint you configured", file=sys.stderr)
    rows: list[dict[str, Any]] = []
    ns.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="copperlint-arms-", ignore_cleanup_errors=True) as tmp:
        env = dict(os.environ, COPPERLINT_RUN_DIR=f"{tmp}/run", COPPERLINT_DATA_DIR=f"{tmp}/data")
        try:
            for board in boards:
                for variant in variants:
                    work = Path(tmp) / f"{board.stem}-{variant}"
                    work.mkdir(parents=True, exist_ok=True)
                    src = board
                    if variant == "stripped":
                        src = work / f"in-{board.name}"
                        strip_board(board, src, ns.strip_count)
                    for arm in arms:
                        if arm == "solver":
                            row = run_solver(src, work, ns.place_mode, ns.seed, ns.budget)
                        else:
                            row = run_agent(src, work, arm, env, ns)
                        row |= {
                            "board": board.stem,
                            "variant": variant,
                            "arm": arm,
                            "provider": ns.provider,
                            "model": ns.model or "",
                        }
                        rows.append(row)
                        with ns.out.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(row, sort_keys=True) + "\n")
        finally:
            subprocess.run(
                [sys.executable, "-m", "copperlint", "stop"], env=env, capture_output=True, cwd=ROOT
            )
    print(table(rows))
    print(f"wrote {ns.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
