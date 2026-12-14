#!/usr/bin/env python3
"""Lint every non-holdout public board and sample violations per rule for manual triage.

Writes under bench/results/local/validity/ (git-ignored): summary.json, one report per board, and for every
rule up to 8 sampled violations rendered with ``copperlint render --focus``. Hold-out boards are linted for
one pooled count line only; nothing else about them is written.

Every implemented rule is covered. With --intent-dir DIR, a board that has DIR/<name>.intent.yaml (a mined
draft, see scripts/mine_labels.py) is linted with that draft's error-free entries approved in memory, so
the rules that need intent run; the draft file is not changed. Routing-stage rules are printed with
"fired / checked" instance counts.

usage: validity.py [--out DIR] [--only NAME ...] [--svg] [--samples N] [--intent-dir DIR]
       [--manifest FILE] [--fetched DIR]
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

FETCHED = ROOT / "fixtures" / "fetched"


def board_path(name: str, entry: dict) -> Path | None:
    fetched = FETCHED / name / Path(entry["pcb"]).name
    if fetched.is_file():
        return fetched
    committed = ROOT / "fixtures" / "boards" / name
    hits = sorted(committed.glob("*.kicad_pcb")) if committed.is_dir() else []
    return hits[0] if hits else None


APPROVER = "validity script"
APPROVED_AT = "2026-01-01T00:00:00Z"


def approved_draft(name: str, pcb: Path, intent_dir: Path) -> tuple[dict | None, str]:
    """The mined draft of ``name`` with every entry free of errors approved in memory, and a note."""
    from copperlint.intent.approval import approve
    from copperlint.intent.entries import entries_by_ref, status_of
    from copperlint.intent.lint import CheckContext, check, entry_findings, loads_intent
    from copperlint.io.kicad_file.reader import load_board
    from copperlint.rules.allowance import allowance_specs
    from copperlint.rules.registry import REGISTRY, load_catalog

    path = intent_dir / f"{name}.intent.yaml"
    if not path.is_file():
        return None, "no draft"
    doc = loads_intent(path.read_text(encoding="utf-8"))
    read = load_board(pcb)
    catalog = load_catalog()
    findings = check(
        doc,
        CheckContext(
            static=read.static,
            placement=read.placement,
            rules=REGISTRY.rules(),
            catalog_ids=frozenset(e.id for e in catalog),
            manual_items=frozenset(e.id for e in catalog if e.tier == "MANUAL"),
            allowable={k: s.bases for k, s in allowance_specs(catalog).items()},
            allow_scopes={k: s.scopes for k, s in allowance_specs(catalog).items()},
        ),
    )
    if any(f.code == "schema" for f in findings):
        return None, "draft does not validate"
    by_entry = entry_findings(findings)
    blocked = {r for r, fs in by_entry.items() if any(f.severity == "error" for f in fs)}
    proposed = [
        r for r, e in entries_by_ref(doc).items() if status_of(e.entry) == "proposed" and r not in blocked
    ]
    out, done = approve(doc, proposed, by=APPROVER, at=APPROVED_AT, blocked=blocked)
    return out, f"{len(done)} entries approved, {len(blocked)} with errors left out"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "local" / "validity")
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--svg", action="store_true", help="write SVG instead of PNG")
    ap.add_argument(
        "--no-project-exclusions", action="store_true", help="ignore DRC exclusions in the .kicad_pro files"
    )
    ap.add_argument("--samples", type=int, default=V.SAMPLE_SIZE)
    ap.add_argument(
        "--intent-dir",
        type=Path,
        default=None,
        help="folder of mined drafts <board>.intent.yaml; approved in memory for the run",
    )
    ap.add_argument(
        "--manifest", type=Path, default=ROOT / "fixtures" / "manifest.toml", help="manifest to read"
    )
    ap.add_argument("--fetched", type=Path, default=None, help="folder holding the fetched boards")
    ns = ap.parse_args()
    global FETCHED
    if ns.fetched is not None:
        FETCHED = ns.fetched

    manifest = tomllib.loads(ns.manifest.read_text(encoding="utf-8"))
    out: Path = ns.out
    (out / "reports").mkdir(parents=True, exist_ok=True)
    per_board: dict[str, list] = {}
    by_rule: dict[str, dict] = {}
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
        intent = None
        if ns.intent_dir is not None:
            try:
                intent, note = approved_draft(name, pcb, ns.intent_dir)
            except Exception as exc:  # noqa: BLE001 - a bad draft must not stop the run
                intent, note = None, f"{type(exc).__name__}: {exc}"
            print(f"intent {name}: {note}")
        try:
            res = lint_board(pcb, intent=intent, project_exclusions=not ns.no_project_exclusions)
        except (PipelineError, Exception) as exc:  # noqa: BLE001 - keep going, record the failure
            failed[name] = f"{type(exc).__name__}: {exc}"
            continue
        vs = res.report["body"]["violations"]
        if entry.get("holdout"):
            holdout[name] = vs  # kept in memory only
            continue
        per_board[name] = vs
        by_rule[name] = res.report["body"]["summary"]["by_rule"]
        paths[name] = pcb
        (out / "reports" / f"{name}.json").write_text(
            json.dumps(res.report, sort_keys=True, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        n_ex = len(res.exclusions.pairs)
        print(f"linted {name}: {len(vs)} violations" + (f" ({n_ex} overlap pairs exempt)" if n_ex else ""))

    rules = V.implemented_rules()
    stats = V.aggregate(per_board, rules, by_rule)
    samples: dict[str, list[dict]] = {}
    ext = "svg" if ns.svg else "png"
    for rule in rules:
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
                "instances_checked": s.instances_checked,
                "instances_fired": s.instances_fired,
                "per_board": dict(s.per_board),
            }
            for r, s in stats.items()
        },
        "samples": samples,
    }
    (out / "summary.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    routing = set(V.implemented_rules("routing"))
    for r, s in stats.items():
        if r not in routing:
            print(
                f"{r:20s} boards {s.boards_fired}/{s.boards_total} instances {s.instances} agg {s.aggregates}"
            )
    if routing:
        print("routing-stage rules (fired / checked instances):")
        for r in sorted(routing):
            s = stats[r]
            print(
                f"{r:20s} boards {s.boards_fired}/{s.boards_total} "
                f"fired / checked {s.fired_over_checked} agg {s.aggregates}"
            )
    if holdout:
        print(V.holdout_line(holdout, rules))
    for n, why in failed.items():
        print(f"FAILED {n}: {why}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
