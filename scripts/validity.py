#!/usr/bin/env python3
"""Lint every non-holdout public board and sample violations per rule for manual triage.

Writes under bench/results/local/validity/ (git-ignored): summary.json, one report per board, and for every
rule up to 8 sampled violations rendered with ``copperlint render --focus``. Hold-out boards are linted for
one pooled count line only; nothing else about them is written.

usage: validity.py [--out DIR] [--only NAME ...] [--svg] [--samples N]
"""

import argparse
import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from copperlint.cli import main as cli_main  # noqa: E402
from copperlint.pipeline import PipelineError, lint_board  # noqa: E402
from copperlint.tools import validity as V  # noqa: E402


def board_path(name: str, entry: dict) -> Path | None:
    fetched = ROOT / "fixtures" / "fetched" / name / Path(entry["pcb"]).name
    if fetched.is_file():
        return fetched
    committed = ROOT / "fixtures" / "boards" / name
    hits = sorted(committed.glob("*.kicad_pcb")) if committed.is_dir() else []
    return hits[0] if hits else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "local" / "validity")
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--svg", action="store_true", help="write SVG instead of PNG")
    ap.add_argument(
        "--no-project-exclusions", action="store_true", help="ignore DRC exclusions in the .kicad_pro files"
    )
    ap.add_argument("--samples", type=int, default=V.SAMPLE_SIZE)
    ns = ap.parse_args()

    manifest = tomllib.loads((ROOT / "fixtures" / "manifest.toml").read_text(encoding="utf-8"))
    out: Path = ns.out
    (out / "reports").mkdir(parents=True, exist_ok=True)
    per_board: dict[str, list] = {}
    holdout: dict[str, list] = {}
    paths: dict[str, Path] = {}
    failed: dict[str, str] = {}
    for entry in manifest["board"]:
        name = entry["name"]
        if ns.only and name not in ns.only:
            continue
        pcb = board_path(name, entry)
        if pcb is None:
            failed[name] = "board file not found"
            continue
        try:
            res = lint_board(pcb, project_exclusions=not ns.no_project_exclusions)
        except (PipelineError, Exception) as exc:  # noqa: BLE001 - keep going, record the failure
            failed[name] = f"{type(exc).__name__}: {exc}"
            continue
        vs = res.report["body"]["violations"]
        if entry.get("holdout"):
            holdout[name] = vs  # kept in memory only
            continue
        per_board[name] = vs
        paths[name] = pcb
        (out / "reports" / f"{name}.json").write_text(
            json.dumps(res.report, sort_keys=True, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        n_ex = len(res.exclusions.pairs)
        print(f"linted {name}: {len(vs)} violations" + (f" ({n_ex} overlap pairs exempt)" if n_ex else ""))

    stats = V.aggregate(per_board)
    samples: dict[str, list[dict]] = {}
    ext = "svg" if ns.svg else "png"
    for rule in V.M1_RULES:
        rows = []
        for i, (board, v) in enumerate(V.sample(per_board, rule, ns.samples)):
            img = out / "samples" / rule / f"{i + 1:02d}-{board}.{ext}"
            img.parent.mkdir(parents=True, exist_ok=True)
            argv = [
                "render", str(paths[board]), "--report", str(out / "reports" / f"{board}.json"),
                "--focus", v["id"], "-o", str(img),
            ]  # fmt: skip
            try:
                rc = cli_main(argv)
            except Exception:  # noqa: BLE001 - one bad render must not stop the run
                rc = 1
            rows.append({"board": board, "image": img.name if rc == 0 else None, "violation": v})
        samples[rule] = rows

    doc = {
        "boards": sorted(per_board),
        "failed": failed,
        "stats": {
            r: {
                "boards_total": s.boards_total,
                "boards_fired": s.boards_fired,
                "instances": s.instances,
                "aggregates": s.aggregates,
                "per_board": dict(s.per_board),
            }
            for r, s in stats.items()
        },
        "samples": samples,
    }
    (out / "summary.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for r, s in stats.items():
        print(f"{r:14s} boards {s.boards_fired}/{s.boards_total} instances {s.instances} agg {s.aggregates}")
    if holdout:
        print(V.holdout_line(holdout))
    for n, why in failed.items():
        print(f"FAILED {n}: {why}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
