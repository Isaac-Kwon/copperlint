#!/usr/bin/env python3
"""Mine draft design intent from the fetched public corpus.

For every board in fixtures/manifest.toml that exists under fixtures/fetched/ (and, with
--include-committed, the boards under fixtures/boards/), reads the board, the sibling .kicad_pro and
.kicad_dru when present, and the schematic files listed for the board or found next to it. Writes one
draft intent per board to bench/results/local/intent/<board>.intent.yaml (git-ignored) and a summary
table to the file given by --report. Fetched files are untrusted data: they are parsed, never run.

usage: mine_labels.py [--only NAME ...] [--out DIR] [--report FILE] [--include-committed] [--mixed]
                      [--patterns]

--mixed also drafts the mixed-signal sections (data_converters, references, ground_domains), all proposed.
--patterns also drafts layout_patterns (arrays, mirrors, chains, banks, edge rails), all proposed.
"""

import argparse
import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from copperlint.tools.label_miner import dump_yaml, mine_board, render_summary_table  # noqa: E402

DEFAULT_REPORT = (
    ROOT.parent.parent / "copperlint" / "docs" / "private" / "share" / "reviews" / "label-miner-m2.md"
)


def read_optional(path: Path) -> str | None:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None


def collect(pcb: Path, sch_names: list[str]) -> dict:
    d = pcb.parent
    sch = {p.name: p.read_text(encoding="utf-8", errors="replace") for p in sorted(d.glob("*.kicad_sch"))}
    root = next((n for n in sch_names if n in sch), pcb.with_suffix(".kicad_sch").name)
    # KiCad 4 / 5 schematics and their symbol cache libraries: only the mixed proposer reads them (pin names)
    legacy = {
        p.name: p.read_text(encoding="utf-8", errors="replace")
        for p in sorted([*d.glob("*.sch"), *d.glob("*.lib")])
    }
    return {
        "pro_text": read_optional(pcb.with_suffix(".kicad_pro")),
        "dru_text": read_optional(pcb.with_suffix(".kicad_dru")),
        "sch_texts": {**sch, **legacy},
        "root_sch": root if root in sch else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "local" / "intent")
    ap.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    ap.add_argument("--include-committed", action="store_true")
    ap.add_argument(
        "--mixed", action="store_true", help="also propose data_converters, references, ground_domains"
    )
    ap.add_argument("--patterns", action="store_true", help="also propose layout_patterns")
    ap.add_argument(
        "--manifest", type=Path, default=ROOT / "fixtures" / "manifest.toml", help="manifest to read"
    )
    ap.add_argument(
        "--fetched",
        type=Path,
        default=ROOT / "fixtures" / "fetched",
        help="folder holding the fetched boards",
    )
    args = ap.parse_args()

    manifest = tomllib.loads(args.manifest.read_text(encoding="utf-8"))
    jobs: list[tuple[str, Path, list[str]]] = []
    for e in manifest["board"]:
        pcb = args.fetched / e["name"] / Path(e["pcb"]).name
        sch = [Path(f["path"]).name for f in e["files"] if f["role"] == "sch"]
        jobs.append((e["name"], pcb, sch))
    if args.include_committed:
        have = {j[0] for j in jobs if j[1].is_file()}
        for pcb in sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb")):
            if pcb.parent.name in have:
                continue
            jobs.append((pcb.parent.name, pcb, []))
    args.out.mkdir(parents=True, exist_ok=True)

    rows, failed, skipped = [], {}, []
    for name, pcb, sch in sorted(jobs):
        if args.only and name not in args.only:
            continue
        if not pcb.is_file():
            skipped.append(name)
            continue
        try:
            res = mine_board(
                name,
                pcb.read_text(encoding="utf-8"),
                mixed=args.mixed,
                patterns=args.patterns,
                **collect(pcb, sch),
            )
        except Exception as exc:  # one bad board must not stop the run
            failed[name] = f"{type(exc).__name__}: {exc}"
            continue
        (args.out / f"{name}.intent.yaml").write_text(dump_yaml(res.doc), encoding="utf-8")
        (args.out / f"{name}.summary.json").write_text(
            json.dumps(res.summary, indent=1, sort_keys=True), encoding="utf-8"
        )
        rows.append(res.summary)
        print(f"ok  {name}: " + ", ".join(f"{k}={v}" for k, v in res.summary["counts"].items() if v))

    lines = ["# Label miner: draft intent per corpus board", "", render_summary_table(rows)]
    ext = sorted({k for r in rows for k in r["extension_keys_used"]})
    lines += ["", f"Net classes with a current hint: {sum(r['current_hints'] for r in rows)}"]
    lines += ["", "Extension keys written (informational only): " + ", ".join(ext), ""]
    for r in rows:
        if r["conflicts"] or r["unmapped"]:
            lines += [f"## {r['board']}", ""]
            lines += [f"- conflict: {c}" for c in r["conflicts"]]
            lines += [f"- unmapped: {u}" for u in r["unmapped"]]
            lines.append("")
    if skipped:
        lines += ["Not fetched: " + ", ".join(skipped), ""]
    for n, why in sorted(failed.items()):
        lines.append(f"FAILED {n}: {why}")
    try:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"report: {args.report}")
    except OSError as exc:
        print(f"report not written: {exc}", file=sys.stderr)
    for n, why in sorted(failed.items()):
        print(f"FAIL {n}: {why}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
