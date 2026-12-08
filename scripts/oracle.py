#!/usr/bin/env python3
"""Routability oracle bench: RUDY congestion (and Freerouting when installed), human vs placed copy.

Two modes:

  oracle.py BOARD PLACED [--out F.json]    one board and one placed copy (e.g. ``copperlint place`` output)
  oracle.py --corpus [--seed 3] [--out F.json]
                                           committed boards + fetched boards: run the placer (seed N,
                                           --mode, default improve; scratch also moves routed parts) into
                                           the scratch folder, then compare with the original

For each board it writes the DSN of both placements into the scratch folder, computes RUDY for both and, when
``java`` and ``COPPERLINT_FREEROUTING_JAR`` are available, routes both and reports completion, vias, length
and time. Without them only RUDY is reported and the router entry says why it was skipped. Hold-out boards
are only counted in one aggregate line. Nothing is written next to a board; the board file is only read.

Freerouting is GPL-3.0 and is only ever started as a separate process (see copperlint.oracle.freerouting).
"""

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from copperlint.io.kicad_file.reader import load_board  # noqa: E402
from copperlint.oracle import freerouting  # noqa: E402
from copperlint.oracle.dsn import build_dsn, write_dsn  # noqa: E402
from copperlint.oracle.netclasses import read_net_classes  # noqa: E402
from copperlint.oracle.rudy import rudy  # noqa: E402

SCRATCH = Path(os.environ.get("COPPERLINT_ORACLE_DIR", "bench/results/local/oracle"))
"""Work and result folder (git-ignored by default); override with COPPERLINT_ORACLE_DIR."""


def plane_nets_of(path: Path) -> frozenset[str]:
    """Plane nets as the facts layer decides them (ground / power nets with a zone or many pins)."""
    from copperlint.pipeline import _board_provider, _load_text_and_board, load_intent  # pyright: ignore

    text, read = _load_text_and_board(path)
    facts = _board_provider(text, read, None)(read.static, read.placement, read.routing, load_intent(None))
    return frozenset(str(n["name"]) for n in facts.get("nets", ()) if n.get("plane_net"))


def measure_pair(
    name: str, human: Path, placed: Path, work: Path, *, timeout_s: float, passes: int
) -> dict[str, Any]:
    h, p = load_board(human), load_board(placed)
    classes = read_net_classes(human)
    planes = plane_nets_of(human)
    row: dict[str, Any] = {
        "board": name,
        "footprints": len(h.static.footprints),
        "copper_layers": len(h.static.stackup.copper_layers),
        "plane_nets": len(planes),
    }
    work.mkdir(parents=True, exist_ok=True)
    for label, read, src in (("human", h, human), ("placed", p, placed)):
        entry: dict[str, Any] = {
            "rudy": rudy(read.static, read.placement, net_classes=classes, plane_nets=planes).as_dict()
        }
        doc = build_dsn(read.static, read.placement, net_classes=classes, plane_nets=planes, name=name)
        dsn = work / f"{name}.{label}.dsn"
        write_dsn(src, dsn, doc, overwrite_copy=True)
        entry["dsn"] = {k: getattr(doc.stats, k) for k in doc.stats.__slots__}
        res = freerouting.run(doc, dsn, work / f"{name}.{label}.ses", timeout_s=timeout_s, passes=passes)
        entry["freerouting"] = res.as_dict()
        row[label] = entry
    hr, pr = row["human"]["rudy"], row["placed"]["rudy"]
    row["delta"] = {
        "total_demand_mm": round(pr["total_demand_mm"] - hr["total_demand_mm"], 3),
        "peak_utilisation": round(pr["peak_utilisation"] - hr["peak_utilisation"], 4),
        "p95_utilisation": round(pr["p95_utilisation"] - hr["p95_utilisation"], 4),
        "total_overflow_mm": round(pr["total_overflow_mm"] - hr["total_overflow_mm"], 3),
    }
    return row


def corpus_boards() -> list[tuple[str, Path, bool]]:
    """(name, path, holdout) for committed boards and fetched boards."""
    out: dict[str, tuple[Path, bool]] = {}
    for d in sorted((ROOT / "fixtures" / "boards").iterdir()):
        hits = sorted(d.glob("*.kicad_pcb"))
        if hits:
            out[d.name] = (hits[0], False)
    manifest = tomllib.loads((ROOT / "fixtures" / "manifest.toml").read_text(encoding="utf-8"))
    for b in manifest["board"]:
        f = ROOT / "fixtures" / "fetched" / b["name"] / Path(b["pcb"]).name
        if f.is_file():
            out[b["name"]] = (f, bool(b.get("holdout")))
        elif b["name"] in out:
            out[b["name"]] = (out[b["name"]][0], bool(b.get("holdout")))
    return [(n, p, h) for n, (p, h) in sorted(out.items())]


def place_copy(board: Path, dest: Path, seed: int, mode: str, budget: int | None) -> Path:
    from copperlint.placing import DEFAULT_BUDGET, place_board
    from copperlint.solver.place import PlaceConfig

    cfg = PlaceConfig(
        seed=seed,
        mode=mode,  # type: ignore[arg-type]
        move_routed=(mode == "scratch"),
        max_candidates=budget if budget is not None else DEFAULT_BUDGET,
    )
    place_board(board, dest, config=cfg, overwrite_copy=True)
    return dest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board", nargs="?", type=Path)
    ap.add_argument("placed", nargs="?", type=Path)
    ap.add_argument("--corpus", action="store_true")
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--mode", choices=("improve", "readjust", "scratch"), default="improve")
    ap.add_argument(
        "--budget", type=int, help="placer candidate-evaluation cap (default: the placer default)"
    )
    ap.add_argument("--reuse", action="store_true", help="keep placed copies already in the scratch folder")
    ap.add_argument("--only", nargs="*", default=[])
    ap.add_argument("--out", type=Path, default=SCRATCH / "oracle.json")
    ap.add_argument("--timeout", type=float, default=freerouting.DEFAULT_TIMEOUT_S)
    ap.add_argument("--passes", type=int, default=freerouting.DEFAULT_PASSES)
    ns = ap.parse_args()
    ok, why = freerouting.availability()
    print(f"freerouting: {'available' if ok else 'skipped'} ({why})")
    rows: list[dict[str, Any]] = []
    holdout_rows: list[dict[str, Any]] = []
    if ns.corpus:
        for name, path, holdout in corpus_boards():
            if ns.only and name not in ns.only:
                continue
            work = SCRATCH / "work" / ns.mode / name
            work.mkdir(parents=True, exist_ok=True)
            try:
                placed = work / f"{name}.placed.kicad_pcb"
                if not (ns.reuse and placed.is_file()):
                    place_copy(path, placed, ns.seed, ns.mode, ns.budget)
                row = measure_pair(name, path, placed, work, timeout_s=ns.timeout, passes=ns.passes)
            except Exception as exc:  # report and go on: one bad board must not stop the bench
                (holdout_rows if holdout else rows).append(
                    {"board": name, "error": f"{type(exc).__name__}: {exc}"}
                )
                print(f"{name}: error {exc}")
                continue
            if holdout:
                holdout_rows.append(row)
                continue
            rows.append(row)
            hr, pr = row["human"]["rudy"], row["placed"]["rudy"]
            print(
                f"{name:<30} peak {hr['peak_utilisation']:.2f} -> {pr['peak_utilisation']:.2f}"
                f"  p95 {hr['p95_utilisation']:.2f} -> {pr['p95_utilisation']:.2f}"
                f"  demand {hr['total_demand_mm']:.0f} -> {pr['total_demand_mm']:.0f} mm"
                f"  pads off board {hr['pads_outside']} -> {pr['pads_outside']}"
            )
    elif ns.board and ns.placed:
        row = measure_pair(
            ns.board.stem,
            ns.board,
            ns.placed,
            SCRATCH / "work" / ns.board.stem,
            timeout_s=ns.timeout,
            passes=ns.passes,
        )
        rows.append(row)
        print(json.dumps(row["delta"]))
    else:
        ap.error("give BOARD PLACED or --corpus")
    ok_rows = [r for r in holdout_rows if "error" not in r]
    summary: dict[str, Any] = {
        "freerouting": {"available": ok, "detail": why},
        "boards": rows,
        "holdout": {
            "count": len(holdout_rows),
            "p95_util_not_worse": sum(
                1
                for r in ok_rows
                if r["placed"]["rudy"]["p95_utilisation"] <= r["human"]["rudy"]["p95_utilisation"]
            ),
            "errors": len(holdout_rows) - len(ok_rows),
        },
    }
    ns.out.parent.mkdir(parents=True, exist_ok=True)
    ns.out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    h = summary["holdout"]
    print(
        f"hold-out boards: {h['count']} measured, p95 utilisation not worse on "
        f"{h['p95_util_not_worse']}, errors {h['errors']}"
    )
    print(f"wrote {ns.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
