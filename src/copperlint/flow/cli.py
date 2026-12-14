"""``copperlint flow BOARD``: where a board stands between schematic and placed board, and what to do next.

Reads the board, the intent file and the document store; with ``--drc`` runs KiCad's DRC on a temporary
copy.
Writes nothing, except ``--skip`` / ``--unskip``, which change ``<board dir>/copperlint/flow.yaml`` only.

Exit codes: 0 fine, 2 usage or input error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from copperlint.flow.model import STAGES, evaluate
from copperlint.flow.signoff import drc_items, open_hard
from copperlint.flow.state import StateError, load_state, set_skip

EXIT_OK = 0
EXIT_ERROR = 2
DEFAULT_INTENT = Path("copperlint") / "design_intent.yaml"
MARK = {"done": "done", "todo": "todo", "optional": "opt", "waiting": "wait", "skipped": "skip"}


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "flow",
        help="schematic to placed board: show each stage, where the board stands and what to do next",
    )
    p.add_argument("board", type=Path)
    p.add_argument(
        "--intent", type=Path, help="design intent YAML (default: <board dir>/copperlint/design_intent.yaml)"
    )
    p.add_argument("--fab", help="fab profile name or path (default: the intent file's project.fab_profile)")
    p.add_argument(
        "--drc", action="store_true", help="also run KiCad's DRC (needs kicad-cli) for the check stage"
    )
    p.add_argument("--json", action="store_true", help="print the flow as JSON (schema copperlint/flow@0)")
    p.add_argument(
        "--skip", choices=STAGES, metavar="STAGE", help="mark a stage as skipped (a person's action)"
    )
    p.add_argument("--unskip", choices=STAGES, metavar="STAGE", help="take a skip back")
    p.add_argument("--by", help="your name; recorded with --skip")
    p.add_argument("--note", default="", help="why the stage is skipped (with --skip)")


def flow_for_board(
    board: Path, *, intent: Path | None = None, fab: str | None = None, drc: bool = False
) -> dict[str, Any]:
    """The flow document of a board file. Raises ``PipelineError`` or ``StateError`` on unreadable input."""
    import copperlint.rules.builtin  # noqa: F401  (registers the built-in rules)
    from copperlint.flow.inputs import build
    from copperlint.intent.lint import check, counts, loads_intent
    from copperlint.io.documents import DocStore
    from copperlint.io.kicad_file.reader import ReadError, load_board
    from copperlint.pipeline import PipelineError, default_ruleset, lint_board, overlap_enabled, run_drc
    from copperlint.rules.allowance import allowance_specs, resolve_allowances
    from copperlint.tools.intent_cli import _context  # pyright: ignore[reportPrivateUsage]

    try:
        read = load_board(board)
    except (OSError, UnicodeDecodeError, ReadError) as exc:
        raise PipelineError(f"cannot read board {board}: {exc}") from exc
    ipath = intent if intent is not None else Path(board).parent / DEFAULT_INTENT
    doc: dict[str, Any] | None = None
    errors = 0
    if ipath.is_file():
        try:
            doc = loads_intent(ipath.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise PipelineError(f"cannot read {ipath}: {exc}") from exc
        errors = counts(check(doc, _context(board)))["error"]
    from copperlint.intent.entries import as_map

    named = as_map(as_map(doc).get("project")).get("fab_profile")
    fab_spec = fab or (named if isinstance(named, str) and named else None)
    try:
        res = lint_board(board, fab=fab_spec, intent=ipath if doc is not None and not errors else None)
    except PipelineError:
        res = lint_board(board, fab=fab_spec)
        errors = max(errors, 1)
    state = load_state(board)
    drc_hard: int | None = None
    excluded = 0
    if drc:
        rs = default_ruleset()
        details: dict[str, Any] = {}
        vs, _, _ = run_drc(
            board,
            read.static,
            read.placement,
            drop_overlap=overlap_enabled(rs, doc or {"attestations": []}),
            details=details,
        )
        allowances = resolve_allowances(read.static, doc or {}, allowance_specs(rs.catalog))
        kept = allowances.split_drc(vs)[0]
        drc_hard, excluded = open_hard(drc_items(kept, details), state.drc_exclusions)
    fi = build(
        mode="file",
        board_path=str(board),
        intent_path=str(ipath),
        static=read.static,
        placement=read.placement,
        warnings=[w.kind for w in read.warnings],
        report_body=res.report["body"],
        intent_doc=doc,
        intent_errors=errors,
        records=DocStore.from_env().records(),
        drc_hard=drc_hard,
        skipped=state.skipped,
        drc_excluded=excluded,
        signoff=state.signoff,
    )
    return evaluate(fi)


def render_text(flow: Mapping[str, Any]) -> str:
    """The flow for a terminal: one line per stage, then the ways to do the current one."""
    lines = [f"Board: {flow.get('board') or '-'}", ""]
    current = flow.get("current")
    for k, st in enumerate(flow["stages"], 1):
        arrow = ">" if st["id"] == current else " "
        lines.append(f"{arrow} [{MARK[st['status']]:<4}] {k:>2}. {st['title']}")
        for w in textwrap.wrap(st["summary"], 96):
            lines.append(f"{'':14}{w}")
        if st.get("skipped"):
            s = st["skipped"]
            lines.append(
                f"{'':14}skipped by {s['by']} at {s['at']}" + (f": {s['note']}" if s.get("note") else "")
            )
    lines.append("")
    lines.append(f"Next: {flow['next']}")
    if current is not None:
        st = next(s for s in flow["stages"] if s["id"] == current)
        if st.get("needs"):
            lines.append(f"  (waits for: {', '.join(st['needs'])})")
        for a in st["actions"]:
            if a["kind"] == "ui":
                continue
            lines.append(f"  - {a['label']}:")
            body = a.get("command") or a.get("text") or a.get("prompt") or a.get("tool") or ""
            if a.get("command"):
                lines.append(f"      {body}")
                if a.get("text"):
                    lines.extend(f"      {w}" for w in textwrap.wrap(a["text"], 90))
            else:
                lines.extend(f"      {w}" for w in textwrap.wrap(body, 90))
        if st["skippable"]:
            lines.append(
                f"  - or skip it: copperlint flow {_q(flow.get('board'))} --skip {current} --by NAME"
            )
    return "\n".join(lines) + "\n"


def _q(s: object) -> str:
    t = str(s or "BOARD")
    return f'"{t}"' if " " in t else t


def run(ns: argparse.Namespace) -> int:
    from copperlint.pipeline import PipelineError

    try:
        if ns.skip or ns.unskip:
            if os.environ.get("COPPERLINT_AGENT"):
                raise StateError(
                    "skipping a stage is a person's action; this session is marked as an agent session"
                )
            if ns.skip and ns.unskip:
                raise StateError("give --skip or --unskip, not both")
            stage = ns.skip or ns.unskip
            set_skip(ns.board, stage, by=ns.by, note=ns.note, skip=bool(ns.skip))
        flow = flow_for_board(ns.board, intent=ns.intent, fab=ns.fab, drc=ns.drc)
    except (PipelineError, StateError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if ns.json:
        json.dump(flow, sys.stdout, sort_keys=True, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(render_text(flow))
    return EXIT_OK
