#!/usr/bin/env python3
"""Measure placement statistics on the fetched public corpus.

Reads every board listed in fixtures/manifest.toml that exists under fixtures/fetched/ (and the
committed boards under fixtures/boards/ when --include-committed is given), with the board reader
only. Writes bench/results/local/corpus_stats.json and corpus_stats.md (git-ignored).

usage: corpus_stats.py [--only NAME ...] [--no-heights] [--roles facts|name] [--out DIR]
"""

import argparse
import json
import sys
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from copperlint.io.component_loader import ComponentKnowledge, ModelLocations, scan_board_models  # noqa: E402
from copperlint.io.kicad_file.reader import load_board  # noqa: E402
from copperlint.tools.corpus_stats import (  # noqa: E402
    build_report,
    heuristic_roles,
    measure_board,
    name_based_roles,
    render_markdown,
)  # noqa: E402


def heights_mm(pcb: Path, static) -> dict[str, float]:  # type: ignore[no-untyped-def]
    """Model heights in mm by footprint key; boards whose 3D models are not installed give few or none."""
    know = ComponentKnowledge(ModelLocations.from_environment())
    entries = {e.ref: e for e in scan_board_models(pcb.read_text(encoding="utf-8"))}
    out: dict[str, float] = {}
    for fp in static.footprints:
        e = entries.get(fp.ref)
        if e is None:
            continue
        h = know.height_nm(e.model_path, e.transform)
        if h is not None:
            out[fp.key] = h / 1e6
    know.cache.save()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--no-heights", action="store_true")
    ap.add_argument(
        "--roles", choices=("facts", "name"), default="facts", help="role source (name: the earlier guess)"
    )
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "local")
    args = ap.parse_args()

    roles_fn = heuristic_roles if args.roles == "facts" else name_based_roles
    manifest = tomllib.loads((ROOT / "fixtures" / "manifest.toml").read_text(encoding="utf-8"))
    measured = {}
    holdout: dict[str, bool] = {}
    skipped: dict[str, str] = {}
    for entry in manifest["board"]:
        name = entry["name"]
        if args.only and name not in args.only:
            continue
        pcb = ROOT / "fixtures" / "fetched" / name / Path(entry["pcb"]).name
        if not pcb.is_file():
            skipped[name] = "not fetched"
            continue
        t0 = time.perf_counter()
        try:
            res = load_board(pcb)
            h = {} if args.no_heights else heights_mm(pcb, res.static)
            measured[name] = measure_board(res.static, res.placement, roles_fn=roles_fn, heights_mm=h)
        except Exception as exc:  # noqa: BLE001 - one bad board must not stop the run
            skipped[name] = f"{type(exc).__name__}: {exc}"
            continue
        holdout[name] = bool(entry.get("holdout", False))
        print(f"{name}: {time.perf_counter() - t0:.1f}s, heights known {len(h)}", file=sys.stderr)

    report = build_report(measured, holdout, skipped)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "corpus_stats.json").write_text(
        json.dumps(report, indent=1, sort_keys=True), encoding="utf-8"
    )
    (args.out / "corpus_stats.md").write_text(render_markdown(report), encoding="utf-8")
    print(f"wrote {args.out / 'corpus_stats.json'}; skipped: {skipped or 'none'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
