"""``copperlint dru``: compile approved intent and a fab profile into KiCad custom rules.

Default: print the managed block. ``--write`` puts it into ``<board stem>.copperlint.kicad_dru`` next to the
board; ``--in-place`` edits the project's own ``<board stem>.kicad_dru`` between the markers after a backup;
``--out FILE`` writes a block-only file elsewhere. The ``.kicad_pcb`` and ``.kicad_pro`` are never written.
``--check`` runs ``kicad-cli pcb drc`` on a temporary copy with the resulting rules and a canary rule and
reports whether KiCad read the whole file (kicad-cli drops a rules file with a syntax error without a word).

Exit codes: 0 fine, 1 the check found the rules not loaded, 2 usage or input error.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from copperlint.core.model import BoardStatic
from copperlint.intent.dru import (
    CANARY_NAME,
    DruError,
    DruOptions,
    DruResult,
    check_syntax,
    compile_dru,
    merge_block,
    with_canary,
)

EXIT_OK = 0
EXIT_NOT_LOADED = 1
EXIT_ERROR = 2
DEFAULT_INTENT = Path("copperlint") / "design_intent.yaml"
_NEVER_WRITE = (".kicad_pcb", ".kicad_pro", ".kicad_sch", ".kicad_prl", ".kicad_pcb-bak")


class CliError(Exception):
    pass


def add_parser(sub: Any) -> None:
    p = sub.add_parser("dru", help="compile approved intent and the fab profile into KiCad custom rules")
    p.add_argument("board", type=Path, help="the .kicad_pcb file (read only)")
    p.add_argument(
        "--intent", type=Path, help="intent file (default: <board dir>/copperlint/design_intent.yaml)"
    )
    p.add_argument("--fab", help="fab profile name or path (default: the intent's project.fab_profile)")
    p.add_argument("--copper-oz", type=float, default=1.0, help="copper weight of the fab keys to use")
    p.add_argument(
        "--delta-t", type=float, default=10.0, help="temperature rise (C) for current-derived widths"
    )
    where = p.add_mutually_exclusive_group()
    where.add_argument(
        "--write", action="store_true", help="write <board stem>.copperlint.kicad_dru next to the board"
    )
    where.add_argument(
        "--in-place",
        action="store_true",
        help="edit <board stem>.kicad_dru between the copperlint markers (backup first)",
    )
    where.add_argument("--out", type=Path, help="write the rules file here (merged by markers if it exists)")
    p.add_argument(
        "--force-block", action="store_true", help="replace the block even if it was edited by hand"
    )
    p.add_argument(
        "--check", action="store_true", help="run kicad-cli DRC on a copy and confirm the rules load"
    )
    p.add_argument("--kicad-cli", type=Path, help="path of kicad-cli (default: found as for lint --drc)")
    p.add_argument("--quiet", action="store_true", help="no summary on stderr")


# --------------------------------------------------------------------------- files


def _read_text(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(f"cannot read {path}: {exc}") from exc


def _backup(path: Path) -> Path:
    n = 1
    while True:
        dest = path.with_name(path.name + (".copperlint.bak" if n == 1 else f".copperlint.bak{n}"))
        if not dest.exists():
            shutil.copyfile(path, dest)
            return dest
        n += 1


def _safe_write(path: Path, text: str, board: Path) -> None:
    if path.name.endswith(_NEVER_WRITE) or path.resolve() == board.resolve():
        raise CliError(f"refusing to write {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- check


@dataclass(frozen=True, slots=True)
class CheckResult:
    syntax: tuple[str, ...]
    loaded: bool | None
    """True when KiCad reported the canary (the whole file was read); False when it did not; None when the
    board has no footprint to trigger it."""
    hits: dict[str, int]
    """Rule name -> violations whose text names it; ``diff_pair_gap_out_of_range`` and
    ``diff_pair_uncoupled_length_too_long`` do not name their rule and are counted under their type."""
    types: dict[str, int]
    stdout: str


_RULE_RE = re.compile(r"\(rule '([^']+)'")


def check_rules(board: Path, rules_text: str, *, cli: Any = None) -> CheckResult:
    """Run DRC on a temporary copy of ``board`` with ``rules_text`` (plus the canary rule)."""
    from copperlint.io.kicad_file.kicad_cli import KicadCli

    exe = cli if cli is not None else KicadCli()
    syntax = tuple(check_syntax(rules_text))
    run = exe.run_drc(board, extra_rules=with_canary(rules_text))
    hits: Counter[str] = Counter()
    types: Counter[str] = Counter()
    for v in run.report.get("violations", []):
        desc = str(v.get("description", ""))
        types[str(v.get("type", ""))] += 1
        for name in _RULE_RE.findall(desc):
            hits[name] += 1
        if v.get("type") in ("diff_pair_gap_out_of_range", "diff_pair_uncoupled_length_too_long"):
            hits[str(v.get("type"))] += 1
    canary = hits.pop(CANARY_NAME, 0)
    # KiCad 10.0.4 stops reporting the canary once a rule that tests items against a board rule area fires,
    # so a violation of any generated rule proves the file was read as well
    read = canary or any(n.startswith("copperlint_") for n in hits)
    loaded: bool | None = True if read else (False if _has_footprint(board) else None)
    return CheckResult(syntax, loaded, dict(sorted(hits.items())), dict(sorted(types.items())), run.stdout)


def _cli(exe: Path | None) -> Any:
    from copperlint.io.kicad_file.kicad_cli import KicadCli, KicadCliError

    try:
        return KicadCli(exe)
    except KicadCliError as exc:
        raise CliError(str(exc)) from exc


def _has_footprint(board: Path) -> bool:
    try:
        return "(footprint " in board.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False


# --------------------------------------------------------------------------- run


def compile_for_board(
    board: Path,
    intent_path: Path | None,
    fab_spec: str | None,
    options: DruOptions,
) -> tuple[DruResult, BoardStatic]:
    from copperlint.io.kicad_file.reader import ReadError, load_board
    from copperlint.pipeline import PipelineError, load_fab, load_intent

    try:
        static = load_board(board).static
    except (OSError, UnicodeDecodeError, ReadError) as exc:
        raise CliError(f"cannot read board {board}: {exc}") from exc
    path = intent_path
    if path is None:
        cand = board.resolve().parent / DEFAULT_INTENT
        path = cand if cand.is_file() else None
    try:
        intent = load_intent(path)
        spec = fab_spec
        project = intent.get("project")
        if spec is None and isinstance(project, dict) and isinstance(project.get("fab_profile"), str):
            spec = str(project["fab_profile"])  # pyright: ignore[reportUnknownArgumentType]
        fab = load_fab(spec) if spec else {}
    except PipelineError as exc:
        raise CliError(str(exc)) from exc
    return compile_dru(intent, fab, static, options), static


def _summary(res: DruResult) -> str:
    lines = [f"{len(res.rules)} rules compiled"]
    lines += [f"note: {n}" for n in res.notes]
    lines += [f"not compiled (not approved): {', '.join(res.ignored)}"] if res.ignored else []
    lines += [f"no KiCad equivalent / skipped: {s.origin}: {s.reason}" for s in res.skipped]
    return "\n".join(lines) + "\n"


def _target(ns: argparse.Namespace) -> Path | None:
    stem = ns.board.with_suffix("")
    if ns.write:
        return stem.with_name(stem.name + ".copperlint.kicad_dru")
    if ns.in_place:
        return stem.with_suffix(".kicad_dru")
    return ns.out


def run(ns: argparse.Namespace) -> int:
    try:
        return _run(ns)
    except (CliError, DruError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _run(ns: argparse.Namespace) -> int:
    board: Path = ns.board
    if not board.is_file():
        raise CliError(f"board not found: {board}")
    res, _static = compile_for_board(board, ns.intent, ns.fab, DruOptions(ns.copper_oz, ns.delta_t))
    target = _target(ns)
    existing = _read_text(target) if target is not None else None
    merged = merge_block(existing, res.block, force=ns.force_block)
    if not ns.quiet:
        sys.stderr.write(_summary(res))
    code = EXIT_OK
    if ns.check:
        cr = check_rules(board, merged, cli=_cli(ns.kicad_cli))
        if cr.syntax:
            sys.stderr.write("syntax problems: " + "; ".join(cr.syntax) + "\n")
        state = {True: "loaded", False: "NOT loaded (KiCad dropped the file)", None: "unknown (no footprint)"}
        sys.stderr.write(f"kicad-cli DRC: rules {state[cr.loaded]}\n")
        for name, n in cr.hits.items():
            sys.stderr.write(f"  {name}: {n} violation(s)\n")
        if cr.loaded is False or cr.syntax:
            code = EXIT_NOT_LOADED
    if target is None:
        sys.stdout.write(res.block)
        return code
    if existing is not None and target.is_file() and ns.in_place:
        bak = _backup(target)
        sys.stderr.write(f"backup: {bak}\n")
    _safe_write(target, merged, board)
    sys.stderr.write(f"wrote {target}\n")
    if ns.write and not target.with_name(board.stem + ".kicad_dru").exists():
        sys.stderr.write(
            f"KiCad reads only {board.stem}.kicad_dru: copy or rename this file, or use --in-place\n"
        )
    return code
