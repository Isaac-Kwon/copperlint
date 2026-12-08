"""``copperlint documents ...`` and ``copperlint constraints ...``: the manual path for datasheets.

``documents``: ``add`` a local PDF or HTML file to the local store (by the sha256 of its bytes), ``list`` the
store, ``missing`` parts of a board without a stored document, ``show`` a document's page text, ``cited``
which intent entries cite which document pages, ``fetch`` (refused: fetching is off), ``log``.
``constraints``: ``verify`` every citation of an intent file against the store, ``add`` a ``limits`` entry
with a citation (proposed; ``--approve --by NAME`` hands it to the approve command).

Nothing here makes a network request. Writes: the document store, and (``constraints add``) the intent file
and its approval log. Never the board.

Exit codes: 0 fine, 1 findings (a citation not found; with ``missing --strict`` a part without a document),
2 usage, input or refused fetch.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from copperlint.core.model import BoardStatic, Footprint
from copperlint.intent.approval import is_human
from copperlint.intent.entries import as_list, as_map, entries_by_ref
from copperlint.intent.evidence import (
    bind_parts,
    citations_of,
    field_ci,
    mpn_match,
    mpn_of,
)
from copperlint.io.doc_fetch import FetchRefused, check_fetch, datasheet_urls
from copperlint.io.documents import DocInfo, DocStore, DocumentError, check_entry_citations
from copperlint.tools.intent_cli import (
    EXIT_ERROR,
    EXIT_FINDINGS,
    EXIT_OK,
    CliError,
    _load_board,  # pyright: ignore[reportPrivateUsage]
    _read_doc,  # pyright: ignore[reportPrivateUsage]
    _run_approve,  # pyright: ignore[reportPrivateUsage]
    _safe_write,  # pyright: ignore[reportPrivateUsage]
    _target,  # pyright: ignore[reportPrivateUsage]
)

QUOTE_SHOWN = 70
_ID_BAD = re.compile(r"[^A-Za-z0-9_-]+")


# --------------------------------------------------------------------------- parser


def add_parser(sub: Any) -> None:
    d = sub.add_parser("documents", help="local datasheet store: add, list, missing, show, cited, fetch, log")
    dsub = d.add_subparsers(dest="documents_command", required=True)

    a = dsub.add_parser("add", help="copy a local PDF or HTML file into the store; prints the document id")
    a.add_argument("file", type=Path)
    a.add_argument("--mpn", help="part number the document is for (matched against the parts' MPN / Value)")
    a.add_argument("--url", help="where you got it (recorded only; never requested)")
    a.add_argument("--title")

    ls = dsub.add_parser("list", help="documents in the store, sorted by part number then id")
    ls.add_argument("--json", action="store_true")

    m = dsub.add_parser("missing", help="parts of a board that have no stored document")
    m.add_argument("--board", type=Path, required=True)
    m.add_argument(
        "--all-parts",
        action="store_true",
        help="also parts without MPN or Datasheet field (ICs are always listed)",
    )
    m.add_argument("--strict", action="store_true", help="exit 1 when any part has no document")
    m.add_argument("--json", action="store_true")

    s = dsub.add_parser("show", help="print a document's extracted text")
    s.add_argument("doc", help="document id, sha256:<64 hex>")
    s.add_argument("--pages", metavar="A-B", help="only these pages (1-based, e.g. 3 or 2-4)")
    s.add_argument("--find", metavar="TEXT", help="print only the lines containing TEXT (case-insensitive)")

    c = dsub.add_parser("cited", help="which intent entries cite which document pages")
    c.add_argument("--intent", type=Path)
    c.add_argument("--board", type=Path)
    c.add_argument("--json", action="store_true")

    f = dsub.add_parser("fetch", help="fetch datasheets (refused: fetching is off; use `documents add`)")
    f.add_argument("--board", type=Path, required=True)
    f.add_argument("--intent", type=Path)
    f.add_argument("--refs", help="comma-separated references")
    f.add_argument("--refresh", action="store_true")

    dsub.add_parser("log", help="outbound request log (empty while fetching is off)")

    k = sub.add_parser("constraints", help="check and add cited board-specific limits")
    ksub = k.add_subparsers(dest="constraints_command", required=True)
    v = ksub.add_parser("verify", help="check every citation of an intent file against the store")
    v.add_argument("--intent", type=Path)
    v.add_argument("--board", type=Path, help="adds the part-number check")
    v.add_argument("--json", action="store_true")

    ad = ksub.add_parser("add", help="add a proposed limits entry with a citation")
    ad.add_argument("--board", type=Path, required=True)
    ad.add_argument("--intent", type=Path, help="default: <board dir>/copperlint/design_intent.yaml")
    ad.add_argument("--rule", required=True, help="rule id, e.g. PROX-DECAP")
    ad.add_argument("--param", required=True, help="rule parameter, e.g. max_distance_mm")
    ad.add_argument("--value", required=True, help="number, true/false or text")
    sel = ad.add_mutually_exclusive_group(required=True)
    sel.add_argument("--part", help="reference or component id")
    sel.add_argument("--pin", help="<part>.<pad or pin function>")
    sel.add_argument("--net")
    sel.add_argument("--pair", help="two parts or pins, comma-separated")
    ad.add_argument("--id", help="entry id (default: built from rule, param and target)")
    ad.add_argument("--doc", help="document id from `documents add`")
    ad.add_argument("--page", type=int)
    ad.add_argument("--quote", help="verbatim text from the document (at least 12 characters)")
    ad.add_argument(
        "--ref-text", help="bibliographic text when there is no document file (never auto-approved)"
    )
    ad.add_argument("--note")
    ad.add_argument("--approve", action="store_true", help="then approve it (needs --by)")
    ad.add_argument("--by", help="your name; recorded as the author and the approver")


# --------------------------------------------------------------------------- helpers


def _store() -> DocStore:
    return DocStore.from_env()


def _json(obj: object) -> None:
    json.dump(obj, sys.stdout, sort_keys=True, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


def _short(doc: str) -> str:
    return doc[: 7 + 12] if doc.startswith("sha256:") else doc


def _clip(text: str) -> str:
    one = " ".join(text.split())
    return one if len(one) <= QUOTE_SHOWN else one[: QUOTE_SHOWN - 3] + "..."


def _optional_intent(ns: argparse.Namespace) -> dict[str, Any]:
    path = _target(ns)
    return _read_doc(path)


# --------------------------------------------------------------------------- documents


def _run_add(ns: argparse.Namespace) -> int:
    try:
        info = _store().register_file(ns.file, mpn=ns.mpn, url=ns.url, title=ns.title)
    except OSError as exc:
        raise CliError(f"cannot read {ns.file}: {exc}") from exc
    except DocumentError as exc:
        raise CliError(str(exc)) from exc
    print(info.doc)
    return EXIT_OK


def _info_row(r: DocInfo) -> dict[str, Any]:
    return {
        "doc": r.doc,
        "kind": r.kind,
        "bytes": r.bytes,
        "origin": r.origin,
        "mpn": r.mpn,
        "title": r.title,
        "url": r.url,
    }


def _run_list(ns: argparse.Namespace) -> int:
    rows = sorted(_store().records(), key=lambda r: ((r.mpn or "").casefold(), r.doc))
    seen: set[str] = set()
    uniq = [r for r in rows if not (r.doc in seen or seen.add(r.doc))]
    if ns.json:
        _json([_info_row(r) for r in uniq])
        return EXIT_OK
    for r in uniq:
        print(f"{r.doc}  {r.kind:<4} {r.bytes:>9}  {r.mpn or '-':<24} {r.title or ''}".rstrip())
    print(f"{len(uniq)} documents")
    return EXIT_OK


def _part_docs(fp: Footprint, records: Sequence[DocInfo]) -> list[str]:
    sheet = (field_ci(fp, "Datasheet") or "").strip()
    out = {r.doc for r in records if mpn_match(r.mpn, fp) or (sheet and sheet in (r.url, r.final_url))}
    return sorted(out)


def missing_rows(static: BoardStatic, records: Sequence[DocInfo], *, all_parts: bool) -> list[dict[str, Any]]:
    from copperlint.intent.facts import classify_role

    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for fp in static.footprints:
        mpn = mpn_of(fp) or ""
        sheet = (field_ci(fp, "Datasheet") or "").strip()
        sheet = "" if sheet == "~" else sheet
        if not (all_parts or mpn or sheet or classify_role(fp) == "ic"):
            continue
        key = (mpn or (field_ci(fp, "Value") or ""), fp.lib_id, sheet)
        g = groups.setdefault(
            key,
            {
                "part": key[0],
                "mpn": mpn or None,
                "lib_id": fp.lib_id,
                "datasheet": sheet or None,
                "refs": [],
                "docs": _part_docs(fp, records),
            },
        )
        g["refs"].append(fp.ref)
    out = sorted(
        groups.values(), key=lambda g: (str(g["part"]).casefold(), g["lib_id"], g["datasheet"] or "")
    )
    for g in out:
        g["refs"] = sorted(g["refs"])
        g["status"] = "have" if g["docs"] else "missing"
    return out


def _run_missing(ns: argparse.Namespace) -> int:
    static, _ = _load_board(ns.board)
    assert static is not None
    rows = missing_rows(static, _store().records(), all_parts=ns.all_parts)
    gone = [r for r in rows if r["status"] == "missing"]
    if ns.json:
        _json(rows)
    else:
        for r in rows:
            docs = ",".join(_short(d) for d in r["docs"]) or "-"
            print(
                f"{r['status']:<8} {r['part'] or '-':<26} {','.join(r['refs']):<24} "
                f"{r['datasheet'] or '-'}  {docs}"
            )
        print(f"{len(gone)} of {len(rows)} part groups without a stored document")
    return EXIT_FINDINGS if ns.strict and gone else EXIT_OK


def _page_range(text: str | None, n: int) -> range:
    if not text:
        return range(1, n + 1)
    m = re.fullmatch(r"(\d+)(?:-(\d+))?", text.strip())
    if m is None:
        raise CliError(f"--pages must look like 3 or 2-4, got {text!r}")
    lo = int(m.group(1))
    hi = int(m.group(2) or lo)
    return range(max(lo, 1), min(hi, n) + 1)


def _run_show(ns: argparse.Namespace) -> int:
    text = _store().text(ns.doc)
    if text is None:
        raise CliError(f"{ns.doc} is not in the store (see `copperlint documents list`)")
    if text.error is not None:
        raise CliError(f"{ns.doc} cannot be read: {text.error} {text.extractor}".strip())
    needle = ns.find.casefold() if ns.find else None
    hits = 0
    for n in _page_range(ns.pages, len(text.pages)):
        body = text.pages[n - 1]
        label = f"page {n}" if text.paged else "text"
        if needle is None:
            print(f"--- {label} ---")
            print(body.rstrip())
            continue
        for line in body.splitlines():
            if needle in line.casefold():
                hits += 1
                print(f"{label}: {line.strip()}")
    if needle is not None:
        print(f"{hits} matching lines")
        return EXIT_OK if hits else EXIT_FINDINGS
    return EXIT_OK


def cited_rows(doc: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ref, e in entries_by_ref(doc).items():
        for cit in citations_of(e.entry):
            out.append(
                {
                    "entry": ref,
                    "status": str(e.entry.get("status", "")),
                    "doc": cit.get("doc"),
                    "page": cit.get("page"),
                    "mpn": cit.get("mpn"),
                    "quote": cit.get("quote"),
                    "ref_text": cit.get("ref_text"),
                }
            )
    return sorted(out, key=lambda r: (str(r["doc"] or "~"), r["page"] or 0, r["entry"]))


def _run_cited(ns: argparse.Namespace) -> int:
    rows = cited_rows(_optional_intent(ns))
    store = _store()
    for r in rows:
        r["in_store"] = bool(r["doc"] and store.info(r["doc"]) is not None)
    if ns.json:
        _json(rows)
        return EXIT_OK
    last: tuple[Any, Any] | None = None
    for r in rows:
        head = (r["doc"], r["page"])
        if head != last:
            where = f"{r['doc'] or '(no document)'}" + (f" page {r['page']}" if r["page"] else "")
            state = "" if not r["doc"] else ("" if r["in_store"] else "  [not in the local store]")
            print(f"{where}{state}")
            last = head
        print(f'  {r["entry"]} ({r["status"]})  "{_clip(str(r["quote"] or r["ref_text"] or ""))}"')
    print(f"{len(rows)} citations")
    return EXIT_OK


def _run_fetch(ns: argparse.Namespace) -> int:
    from copperlint.daemon.runtime import Paths, load_config

    cfg = load_config(Paths.from_env().config_path)
    static, _ = _load_board(ns.board)
    intent = _read_doc(ns.intent) if ns.intent is not None and Path(ns.intent).is_file() else {}
    wanted = set(ns.refs.split(",")) if ns.refs else None
    urls = {
        u: refs
        for u, refs in datasheet_urls(static).items()  # pyright: ignore[reportArgumentType]
        if wanted is None or wanted & set(refs)
    }
    target = next(iter(urls), "(no Datasheet URL on the selected parts)")
    try:
        check_fetch(cfg.documents_fetch, intent, static, target)
    except FetchRefused as exc:
        raise CliError(f"{exc.code}: {exc.message}") from exc
    return EXIT_OK  # pragma: no cover  (check_fetch always raises in this build)


def _run_log(_ns: argparse.Namespace) -> int:
    from copperlint.daemon.runtime import Paths

    p = Paths.from_env().data_dir / "logs" / "documents.jsonl"
    text = p.read_text(encoding="utf-8") if p.is_file() else ""
    sys.stdout.write(text)
    if not text:
        print("no outbound document requests have been made")
    return EXIT_OK


# --------------------------------------------------------------------------- constraints


def _run_verify(ns: argparse.Namespace) -> int:
    doc = _optional_intent(ns)
    static, _ = _load_board(ns.board)
    store = _store()
    rows: list[dict[str, Any]] = []
    for ref, e in entries_by_ref(doc).items():
        if not citations_of(e.entry):
            continue
        for chk in check_entry_citations(e.entry, store, static, doc):
            rows.append({"entry": ref, **chk.as_log()})
    bad = [r for r in rows if r["status"] != "found"]
    if ns.json:
        _json(rows)
    else:
        for r in rows:
            print(
                f"{r['status']:<16} {r['entry']:<32} {_short(str(r['doc'] or '-')):<20} "
                f"page {r['page'] if r['page'] is not None else '-':<4} value {r['value_check']} "
                f"direction {r['direction_check']} mpn {r['mpn_check']}"
            )
        print(f"{len(rows)} citations, {len(bad)} not found")
    return EXIT_FINDINGS if bad else EXIT_OK


def _parse_value(text: str) -> object:
    try:
        v = json.loads(text)
    except ValueError:
        return text
    return v if isinstance(v, (int, float, str, bool)) else text


def _selector(ns: argparse.Namespace) -> tuple[dict[str, Any], str]:
    if ns.part:
        return {"part": ns.part}, ns.part
    if ns.pin:
        return {"pin": ns.pin}, ns.pin
    if ns.net:
        return {"net": ns.net}, ns.net
    pair = [p.strip() for p in str(ns.pair).split(",") if p.strip()]
    if len(pair) != 2:
        raise CliError("--pair needs exactly two comma-separated parts or pins")
    return {"pair": pair}, "_".join(pair)


def _run_add_constraint(ns: argparse.Namespace) -> int:
    from copperlint.intent.lint import dumps_intent

    if ns.approve and not (ns.by and is_human(ns.by)):
        raise CliError("--approve needs --by with a person's name (not a tool or policy label)")
    if ns.by and not is_human(ns.by):
        raise CliError(f"{ns.by!r} is not a person's name")
    if ns.doc is None and ns.ref_text is None:
        raise CliError("give a citation: --doc D [--page N] --quote Q, or --ref-text T --quote Q")
    if not ns.quote:
        raise CliError("--quote is required (verbatim text, at least 12 characters)")
    store = _store()
    cit: dict[str, Any] = {}
    if ns.doc is not None:
        doc_id = ns.doc if ns.doc.startswith("sha256:") else f"sha256:{ns.doc}"
        rec = store.info(doc_id)
        if rec is None:
            raise CliError(f"{doc_id} is not in the store; add it with `copperlint documents add`")
        cit["doc"] = doc_id
        if rec.mpn:
            cit["mpn"] = rec.mpn
        if ns.page is not None:
            cit["page"] = ns.page
    if ns.ref_text is not None:
        cit["ref_text"] = ns.ref_text
    cit["quote"] = ns.quote
    sel, tag = _selector(ns)
    static, _ = _load_board(ns.board)
    assert static is not None
    path = _target(ns)
    doc: dict[str, Any] = (
        _read_doc(path)
        if path.is_file()
        else {"schema": "copperlint/intent@0", "project": {"name": Path(ns.board).stem}}
    )
    entry: dict[str, Any] = {
        "id": ns.id or _ID_BAD.sub("_", f"{ns.rule}_{ns.param}_{tag}").strip("_"),
        "rule": ns.rule,
        "param": ns.param,
        "value": _parse_value(ns.value),
        "on": sel,
        "citations": [cit],
        "provenance": {
            "by": "human",
            "source": ns.by or "copperlint documents",
            "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "status": "proposed",
    }
    if ns.note:
        entry["note"] = ns.note
    from copperlint.rules.tokens import resolve_token

    ids: list[str] = []
    for tok in _tokens_of(sel):
        row = resolve_token(static, doc, tok)
        if row is not None:
            ids.append(static.footprints[row].key)
    if ids:
        entry["bound"] = bind_parts(static, ids)
    if any(as_map(e).get("id") == entry["id"] for e in as_list(doc.get("limits"))):
        raise CliError(f"limits entry {entry['id']!r} exists; pick another --id")
    doc.setdefault("limits", []).append(entry)
    from copperlint.intent.lint import schema_findings

    bad = schema_findings(doc)
    if bad:
        raise CliError(f"the entry does not validate: {bad[0].path}: {bad[0].message}")
    _safe_write(path, dumps_intent(doc), ns.board)
    ref = f"limits/{entry['id']}"
    print(f"proposed {ref} in {path}")
    if ns.approve:
        return _run_approve(
            argparse.Namespace(
                intent=path,
                board=ns.board,
                refs=[ref],
                all_proposed=False,
                auto=False,
                by=ns.by,
                at=None,
                dry_run=False,
            )
        )
    return EXIT_OK


def _tokens_of(sel: dict[str, Any]) -> list[str]:
    """Component tokens a selector names (a pin is ``<part>.<pad>``)."""
    raw = [sel["part"]] if "part" in sel else [sel["pin"]] if "pin" in sel else sel.get("pair", [])
    return [str(t).partition(".")[0] for t in cast("list[Any]", raw)]


# --------------------------------------------------------------------------- dispatch


def run(ns: argparse.Namespace) -> int:
    handlers = {
        ("documents", "add"): _run_add,
        ("documents", "list"): _run_list,
        ("documents", "missing"): _run_missing,
        ("documents", "show"): _run_show,
        ("documents", "cited"): _run_cited,
        ("documents", "fetch"): _run_fetch,
        ("documents", "log"): _run_log,
        ("constraints", "verify"): _run_verify,
        ("constraints", "add"): _run_add_constraint,
    }
    sub = ns.documents_command if ns.command == "documents" else ns.constraints_command
    try:
        return handlers[(ns.command, sub)](ns)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
