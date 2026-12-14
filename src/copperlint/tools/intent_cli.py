"""``copperlint intent check | diff | approve | propose-merge``.

The only place the intent tools touch files. Reads the board (never writes it); writes only the project
intent file the user names with ``--intent`` (or the default ``<board dir>/copperlint/design_intent.yaml``)
and the approval log next to it.

Exit codes: 0 fine, 1 findings (errors; with ``--strict`` also warnings), 2 usage or input error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from copperlint.core.model import BoardStatic, Placement
from copperlint.intent.approval import (
    BUILTIN_NONE,
    Approval,
    ApprovalError,
    Policy,
    approve,
    approve_by_policy,
    check_log,
    log_records,
    log_tail,
    parse_log,
    parse_policy,
    policy_hash,
    verify_log,
)
from copperlint.intent.entries import Finding, as_list, as_map, entries_by_ref, priorities_status, status_of
from copperlint.intent.lint import (
    CheckContext,
    check,
    counts,
    dumps_intent,
    entry_findings,
    has_errors,
    loads_intent,
    policy_schema_errors,
    schema_findings,
)
from copperlint.intent.merge import Change, MergeResult, diff_docs, merge_proposal, render_diff
from copperlint.intent.profiles import Expansion, ProfileError
from copperlint.intent.profiles import expand as expand_interface
from copperlint.io.profile_loader import load_profile

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2
DEFAULT_RELATIVE = Path("copperlint") / "design_intent.yaml"
_PROTECTED_SUFFIXES = (".kicad_pcb", ".kicad_pro", ".kicad_sch", ".kicad_dru", ".kicad_prl")


class CliError(Exception):
    pass


# --------------------------------------------------------------------------- parser


def add_parser(sub: Any) -> None:
    p = sub.add_parser("intent", help="check, diff, approve and merge design intent files")
    isub = p.add_subparsers(dest="intent_command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument(
            "--intent",
            type=Path,
            help="the project intent file (default: <board dir>/copperlint/design_intent.yaml)",
        )
        sp.add_argument(
            "--board",
            type=Path,
            help="the .kicad_pcb file; names, positions and attestations are checked against it",
        )

    c = isub.add_parser("check", help="validate an intent file and check it against the board")
    common(c)
    c.add_argument("--json", action="store_true", help="print findings as JSON")
    c.add_argument("--strict", action="store_true", help="warnings also make the exit code 1")

    d = isub.add_parser("diff", help="entry-level difference between two intent files")
    d.add_argument("old", type=Path)
    d.add_argument("new", type=Path)
    d.add_argument("--json", action="store_true")

    a = isub.add_parser("approve", help="approve proposed entries (a person's action)")
    common(a)
    a.add_argument(
        "refs", nargs="*", help="entry references such as groups/BUCK, anchors/J1, rules/PROX-DECAP"
    )
    a.add_argument("--by", help="your name; recorded with the approval")
    a.add_argument("--all-proposed", action="store_true", help="approve every proposed entry without errors")
    a.add_argument("--auto", action="store_true", help="apply the project's approval policy (needs --board)")
    a.add_argument("--at", help="approval time (default: now, UTC)")
    a.add_argument("--dry-run", action="store_true")

    x = isub.add_parser(
        "expand",
        help="expand approved interface profile entries into a draft of proposed entries (to propose-merge)",
    )
    common(x)
    x.add_argument("--out", type=Path, help="write the draft intent here (default: print it)")

    m = isub.add_parser("propose-merge", help="merge a draft or an agent proposal into the project intent")
    common(m)
    m.add_argument("--from", dest="draft", type=Path, required=True, help="the draft intent file to merge in")
    m.add_argument(
        "--write", action="store_true", help="write the merged file (default: print the diff only)"
    )


# --------------------------------------------------------------------------- helpers


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _target(ns: argparse.Namespace) -> Path:
    if ns.intent is not None:
        return Path(ns.intent)
    if ns.board is not None:
        return Path(ns.board).resolve().parent / DEFAULT_RELATIVE
    raise CliError("give --intent PATH, or --board BOARD to use <board dir>/copperlint/design_intent.yaml")


def _read_doc(path: Path) -> dict[str, Any]:
    try:
        return loads_intent(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise CliError(f"cannot read {path}: {exc}") from exc


def _load_board(board: Path | None) -> tuple[BoardStatic | None, Placement | None]:
    if board is None:
        return None, None
    from copperlint.io.kicad_file.reader import ReadError, load_board

    try:
        res = load_board(board)
    except (OSError, UnicodeDecodeError, ReadError) as exc:
        raise CliError(f"cannot read board {board}: {exc}") from exc
    return res.static, res.placement


def _board_state_hash(board: Path, intent: Path, doc: dict[str, Any]) -> str | None:
    """The state hash ``copperlint lint`` reports for the board with this intent file; computed only when
    a full-board attestation needs it (a scoped one is judged by its own hash)."""
    if not any(isinstance(a, dict) and not a.get("scope") for a in doc.get("attestations") or []):
        return None
    from copperlint.pipeline import PipelineError, lint_board

    try:
        return str(lint_board(board, intent=intent).report["body"]["state_hash"])
    except PipelineError as exc:
        raise CliError(str(exc)) from exc


def _context(board: Path | None, state_hash: str | None = None) -> CheckContext:
    import copperlint.rules.builtin  # noqa: F401  (registers the built-in rules)
    from copperlint.rules.allowance import allowance_specs
    from copperlint.rules.registry import REGISTRY, load_catalog

    static, placement = _load_board(board)
    catalog = load_catalog()
    return CheckContext(
        static=static,
        placement=placement,
        rules=REGISTRY.rules(),
        catalog_ids=frozenset(e.id for e in catalog),
        manual_items=frozenset(e.id for e in catalog if e.tier == "MANUAL"),
        allowable={k: s.bases for k, s in allowance_specs(catalog).items()},
        allow_scopes={k: s.scopes for k, s in allowance_specs(catalog).items()},
        state_hash=state_hash,
    )


def _safe_write(path: Path, text: str, board: Path | None) -> None:
    """Atomic write of an intent or log file; refuses anything that could be a KiCad file."""
    if path.suffix.lower() in _PROTECTED_SUFFIXES or path.name.endswith(_PROTECTED_SUFFIXES):
        raise CliError(f"refusing to write {path}: not an intent file")
    if board is not None and path.resolve() == Path(board).resolve():
        raise CliError("refusing to write the board file")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _log_path(intent: Path) -> Path:
    return intent.with_suffix(".approvals.jsonl")


def _read_log(intent: Path) -> list[dict[str, Any]]:
    p = _log_path(intent)
    if not p.is_file():
        return []
    try:
        return parse_log(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(f"cannot read {p}: {exc}") from exc


def _policy(doc: dict[str, Any], intent: Path) -> Policy:
    ref = str(
        ((doc.get("approval_policy") or {}) if isinstance(doc.get("approval_policy"), dict) else {}).get(
            "ref", "builtin:none"
        )
    )
    if ref == "builtin:none":
        return BUILTIN_NONE
    if ref.startswith("builtin:"):
        raise CliError(f"unknown built-in approval policy {ref}")
    for base in (intent.parent, intent.parent.parent):
        cand = base / ref
        if cand.is_file():
            text = cand.read_text(encoding="utf-8")
            want = doc["approval_policy"].get("hash")
            if want is not None and want != policy_hash(text):
                raise CliError(f"approval policy {cand} does not match the hash recorded in the intent file")
            import yaml

            parsed = yaml.safe_load(text) or {}
            problems = policy_schema_errors(parsed)
            if problems:
                raise CliError(f"approval policy {cand} does not validate: " + "; ".join(problems))
            try:
                return parse_policy(cand.name, parsed)
            except ApprovalError as exc:
                raise CliError(f"approval policy {cand}: {exc}") from exc
    raise CliError(f"approval policy file {ref} not found next to the intent file or in its parent folder")


def _render_findings(findings: Sequence[Finding]) -> str:
    lines = [f"{f.severity:<7} {f.code:<28} {f.path}: {f.message}" for f in findings]
    c = counts(findings)
    lines.append(f"{c['error']} errors, {c['warning']} warnings, {c['info']} info")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- commands


def _run_check(ns: argparse.Namespace) -> int:
    path = _target(ns)
    doc = _read_doc(path)
    state = _board_state_hash(ns.board, path, doc) if ns.board is not None else None
    findings = check(doc, _context(ns.board, state))
    records = _read_log(path)
    if records or any(status_of(e.entry) == "approved" for e in entries_by_ref(doc).values()):
        findings = sorted(
            [*findings, *check_log(doc, records)],
            key=lambda f: ({"error": 0, "warning": 1, "info": 2}[f.severity], f.path, f.code, f.message),
        )
    if ns.json:
        json.dump(
            {"findings": [f.as_dict() for f in findings], "counts": counts(findings)},
            sys.stdout,
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
        )
        sys.stdout.write("\n")
    else:
        sys.stdout.write(_render_findings(findings))
    bad = has_errors(findings) or (ns.strict and counts(findings)["warning"] > 0)
    return EXIT_FINDINGS if bad else EXIT_OK


def _run_diff(ns: argparse.Namespace) -> int:
    changes = diff_docs(_read_doc(ns.old), _read_doc(ns.new))
    if ns.json:
        json.dump([c.as_dict() for c in changes], sys.stdout, sort_keys=True, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(render_diff(changes))
    return EXIT_OK


def approve_file(
    path: Path,
    ctx: CheckContext,
    *,
    refs: Sequence[str] = (),
    by: str | None = None,
    all_proposed: bool = False,
    auto: bool = False,
    at: str | None = None,
    board: Path | None = None,
    dry_run: bool = False,
) -> list[Approval]:
    """Approve entries of the intent file ``path`` (a person's action) and append them to its approval log.

    Shared by ``copperlint intent approve`` and the copperlint window. ``refs`` names entries; with
    ``all_proposed`` every proposed entry without errors; with ``auto`` the project's approval policy. Raises
    ``CliError`` with the reason when nothing may be written; returns what was approved (empty: nothing)."""
    if not (refs or all_proposed or auto):
        raise CliError("name the entries to approve, or use --all-proposed or --auto")
    if (refs or all_proposed) and not by:
        raise CliError("--by NAME is required: approvals record who approved")
    doc = _read_doc(path)
    findings = check(doc, ctx)
    if any(f.code == "schema" for f in findings):
        raise CliError("the intent file does not validate; run `intent check` and fix it first")
    records = _read_log(path)
    problems = verify_log(records)
    if problems:
        raise CliError("the approval log is damaged, refusing to append: " + "; ".join(problems))
    by_entry = entry_findings(findings)
    blocked = {r for r, fs in by_entry.items() if any(f.severity == "error" for f in fs)}
    stamp = at or _now()
    wanted = list(refs)
    if all_proposed:
        wanted += [
            r for r, e in entries_by_ref(doc).items() if status_of(e.entry) == "proposed" and r not in blocked
        ]
        if priorities_status(doc) == "proposed" and "priorities" not in blocked:
            wanted.append("priorities")
    done: list[Approval] = []
    new_doc = doc
    try:
        if wanted:
            new_doc, got = approve(new_doc, sorted(set(wanted)), by=str(by), at=stamp, blocked=blocked)
            done += got
        if auto:
            if ctx.static is None:
                raise CliError("--auto needs --board, to confirm that every name resolves")
            clean = {r for r in entries_by_ref(new_doc) if not by_entry.get(r)}
            new_doc, got = approve_by_policy(new_doc, _policy(doc, path), at=stamp, clean=clean)
            done += got
    except ApprovalError as exc:
        raise CliError("; ".join(exc.reasons)) from exc
    if not done or dry_run:
        return done
    prev, seq = log_tail(records)
    lines = "".join(
        json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n"
        for r in log_records(prev, seq, done, stamp)
    )
    lp = _log_path(path)
    old = lp.read_text(encoding="utf-8") if lp.is_file() else ""
    _safe_write(lp, old + lines, board)  # the log first: a log line without a changed file is harmless
    _safe_write(path, dumps_intent(new_doc), board)
    return done


def _run_approve(ns: argparse.Namespace) -> int:
    if os.environ.get("COPPERLINT_AGENT"):
        raise CliError("approval is a person's action; this session is marked as an agent session")
    if not (ns.refs or ns.all_proposed or ns.auto):
        raise CliError("name the entries to approve, or use --all-proposed or --auto")
    if (ns.refs or ns.all_proposed) and not ns.by:
        raise CliError("--by NAME is required: approvals record who approved")
    path = _target(ns)
    done = approve_file(
        path,
        _context(ns.board),
        refs=ns.refs,
        by=ns.by,
        all_proposed=ns.all_proposed,
        auto=ns.auto,
        at=ns.at,
        board=ns.board,
        dry_run=ns.dry_run,
    )
    for a in done:
        print(f"approved {a.ref} by {a.approved_by}")
    if not done:
        print("nothing to approve")
    return EXIT_OK


@dataclass(frozen=True, slots=True)
class MergeOutcome:
    """What merging a plan into the project intent did (``written``) or would do."""

    path: Path
    result: MergeResult
    changes: list[Change]
    findings: list[Finding]
    valid: bool
    """The merged file validates against the schema (an invalid one is never written)."""
    written: bool


def merge_file(
    path: Path, draft: dict[str, Any], ctx: CheckContext, *, write: bool, board: Path | None = None
) -> MergeOutcome:
    """Merge the plan ``draft`` into the intent file ``path`` as proposed entries (written only with
    ``write`` and when something changed). Shared by ``copperlint intent propose-merge`` and the window."""
    bad = schema_findings(draft)
    if bad:
        raise CliError(f"the plan does not validate: {bad[0].path}: {bad[0].message}")
    base = _read_doc(path) if path.is_file() else {"schema": "copperlint/intent@0"}
    try:
        res = merge_proposal(base, draft, static=ctx.static)
    except ApprovalError as exc:
        raise CliError("merge refused: " + "; ".join(exc.reasons)) from exc
    findings = check(res.doc, ctx)
    changes = diff_docs(base, res.doc)
    valid = not any(f.code == "schema" for f in findings)
    written = bool(write and valid and res.changed)
    if written:
        _safe_write(path, dumps_intent(res.doc), board)
    return MergeOutcome(path, res, changes, findings, valid, written)


def _run_merge(ns: argparse.Namespace) -> int:
    path = _target(ns)
    draft = _read_doc(ns.draft)
    bad = schema_findings(draft)
    if bad:
        raise CliError(f"draft {ns.draft} does not validate: {bad[0].path}: {bad[0].message}")
    out = merge_file(path, draft, _context(ns.board), write=ns.write, board=ns.board)
    res = out.result
    sys.stdout.write(render_diff(out.changes))
    print(
        f"added {len(res.added)}, updated {len(res.updated)}, already present {len(res.duplicates)}, "
        f"refused {len(res.refused)}; aliases added {len(res.aliases_added)}, "
        f"mapped {len(res.aliases_mapped)}"
    )
    for ref, why in res.refused:
        print(f"refused {ref}: {why}")
    for s in res.ignored_sections:
        print(f"ignored section {s}: not agent-writable")
    c = counts(out.findings)
    print(f"merged file: {c['error']} errors, {c['warning']} warnings")
    if not out.valid:
        raise CliError("the merged file does not validate; nothing written")
    if not ns.write:
        print(f"dry run; use --write to write {path}")
        return EXIT_OK
    if not res.changed:
        print("no change; nothing written")
        return EXIT_OK
    print(f"wrote {path}")
    return EXIT_OK


def _run_expand(ns: argparse.Namespace) -> int:
    path = _target(ns)
    doc = _read_doc(path)
    ctx = _context(ns.board)
    if ctx.static is None:
        raise CliError("expand needs --board: the bound nets are checked against it")
    known = frozenset(n.name for n in ctx.static.nets)
    existing = frozenset(
        frozenset((str(as_map(e).get("p")), str(as_map(e).get("n")))) for e in as_list(doc.get("diff_pairs"))
    )
    merged: dict[str, list[dict[str, Any]]] = {}
    incomplete: list[str] = []
    notes: list[str] = []
    count = 0
    for entry in as_list(doc.get("interfaces")):
        e = as_map(entry)
        if e.get("status") != "approved":
            continue
        try:
            profile = load_profile(str(e.get("profile", "")))
            exp = expand_interface(profile, e, known_nets=known, existing_pairs=existing)
        except ProfileError as exc:
            raise CliError(str(exc)) from exc
        count += 1
        for section, items in exp.entries.items():
            merged.setdefault(section, []).extend(items)
        incomplete.extend(exp.incomplete)
        notes.extend(exp.notes)
    if count == 0:
        raise CliError("no approved interfaces entry to expand")
    name = str(as_map(doc.get("project")).get("name", "project"))
    draft = Expansion(merged, tuple(incomplete), tuple(notes)).draft(name)
    text = dumps_intent(draft)
    for line in (*incomplete, *notes):
        print(line, file=sys.stderr)
    if ns.out is None:
        sys.stdout.write(text)
        return EXIT_OK
    _safe_write(ns.out, text, ns.board)
    total = sum(len(v) for v in merged.values())
    print(f"wrote {ns.out}: {total} proposed entries; {len(incomplete)} incomplete")
    return EXIT_OK


def run(ns: argparse.Namespace) -> int:
    handlers = {
        "check": _run_check,
        "diff": _run_diff,
        "approve": _run_approve,
        "propose-merge": _run_merge,
        "expand": _run_expand,
    }
    try:
        return handlers[ns.intent_command](ns)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
