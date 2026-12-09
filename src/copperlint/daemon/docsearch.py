"""The planner's views of a project's documents: the listing, a search and a read by section.

Built on ``projectdocs``: every file is a row of ``list_docs`` (so the exclusions of the walk apply) and is
opened through ``resolve`` (so the path checks apply) and ``read_units`` (so the extraction, its timeout and
its cache are the ones a plain read uses). Nothing here reads a path the listing did not give. Search is
plain: case-insensitive terms (quoted: a phrase) found in a section, ranked by how many terms the section
has, then by hits in its heading and body; ties go by path and line, so a result is deterministic.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from copperlint.daemon import projectdocs as pd

JsonDict = dict[str, Any]
KINDS: Final = ("text", "datasheet", "figure", "all")
DEFAULT_GROUPS: Final = ("text", "datasheet")
MAX_HITS: Final = 100
MAX_TERMS: Final = 8
SEARCH_BUDGET_S: Final = 120.0
"""A search starts no PDF extraction that could end after this much wall time (cached text still counts)."""
PREFIX_BYTES: Final = 64 * 1024
"""How much of a text file the listing reads for its title and outline."""
MAX_HEADING_LINE: Final = 300
MAX_QUERY: Final = 500
MAX_SECTION_ARG: Final = 300
OUTLINE_N: Final = 8
SNIPPET_CHARS: Final = 160
ARGS: Final = ("path", "kind", "query", "section")
"""The arguments that choose what a call shows (the rest, ``session`` and ``cursor``, do not)."""

_ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*)$")
_ADOC = re.compile(r"^(={1,6})[ \t]+(.+)$")
_FENCE = re.compile(r"^ {0,3}(```|~~~)")
_UNDERLINE = re.compile(r"^([=\-~^\"#*+])\1{2,}[ \t]*$")
_WORD_EDGE = re.compile(r"^[\s,;:()\[\]{}]+|[\s,;:()\[\]{}]+$")


@dataclass(frozen=True)
class Section:
    id: str
    heading: tuple[str, ...]
    level: int
    start: int
    """First line (1-based) of the heading, or of the text before the first heading."""
    end: int
    """Last line before the next heading of any level."""
    tree_end: int
    """Last line before the next heading of this level or above (the section with its subsections)."""
    page: int | None = None


def _h(text: str, n: int) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def doc_id(path: str) -> str:
    return _h(path.casefold(), 6)


def _headings(lines: list[str], suffix: str) -> list[tuple[int, int, str]]:
    """``(line, level, title)`` of each heading: ``#`` (markdown), ``=`` (AsciiDoc), underlined titles."""
    out: list[tuple[int, int, str]] = []
    fenced = False
    rst_levels: list[str] = []
    for i, line in enumerate(lines):
        if suffix in (".md", ".markdown") and _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        if len(line) > MAX_HEADING_LINE:  # a headline is short; a long line is text
            continue
        line = line.rstrip()
        m = _ATX.match(line) if suffix in (".md", ".markdown") else None
        if m is None and suffix in (".adoc", ".asciidoc"):
            m = _ADOC.match(line)
        if m is not None:
            title = m.group(2).strip()
            if suffix in (".md", ".markdown"):  # a closing run of # after a space is not part of the title
                bare = title.rstrip("#")
                if bare != title and (not bare or bare[-1] in " \t"):
                    title = bare.rstrip()
            if title:
                out.append((i + 1, len(m.group(1)), title))
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        u = _UNDERLINE.match(nxt)
        if (
            suffix not in (".adoc", ".asciidoc")
            and u is not None
            and line.strip()
            and line == line.lstrip()
            and not _UNDERLINE.match(line)
            and len(nxt.strip()) >= min(len(line.strip()), 3)
            and not line.lstrip().startswith(("-", "*", "+", ">", "|"))
            and (suffix not in (".md", ".markdown") or u.group(1) in "=-")
        ):
            ch = u.group(1)
            if suffix in (".md", ".markdown"):
                level = 1 if ch == "=" else 2
            else:
                if ch not in rst_levels:
                    rst_levels.append(ch)
                level = rst_levels.index(ch) + 1
            out.append((i + 1, level, line.strip()))
    return out


def sections_of(path: str, suffix: str, units: list[pd.Unit]) -> list[Section]:
    """The sections of a document: a text file by its headings (and what precedes the first), a PDF by page,
    HTML as one. Ids are stable while the heading path stays (a repeat of a heading counts up)."""
    did = doc_id(path)
    out: list[Section] = []
    if suffix == ".pdf":
        for page, text in units:
            n = max(1, len(text.split("\n")))
            out.append(Section(f"{did}.p{page}", (f"page {page}",), 1, 1, n, n, page))
        return out
    text = units[0][1] if units else ""
    lines = text.split("\n")
    n = len(lines)
    heads = [] if suffix in (".html", ".htm") else _headings(lines, suffix)
    seen: dict[tuple[str, ...], int] = {}

    def add(heading: tuple[str, ...], level: int, start: int, end: int, tree_end: int) -> None:
        while end > start and not lines[end - 1].strip():
            end -= 1
        tree_end = max(end, tree_end)
        while tree_end > end and not lines[tree_end - 1].strip():
            tree_end -= 1
        k = tuple(x.casefold() for x in heading)
        seen[k] = seen.get(k, 0) + 1
        sid = f"{did}.{_h('/'.join(k) + '#' + str(seen[k]), 6)}"
        out.append(Section(sid, heading, level, start, end, tree_end))

    first = heads[0][0] if heads else n + 1
    if any(x.strip() for x in lines[: first - 1]):
        add((), 0, 1, first - 1, first - 1)
    tree_ends = [n] * len(heads)
    nearer: list[int] = []  # one backwards pass: the next heading of this level or above
    for i in range(len(heads) - 1, -1, -1):
        while nearer and heads[nearer[-1]][1] > heads[i][1]:
            nearer.pop()
        if nearer:
            tree_ends[i] = heads[nearer[-1]][0] - 1
        nearer.append(i)
    stack: list[tuple[int, str]] = []
    for i, (ln, level, title) in enumerate(heads):
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        nxt = heads[i + 1][0] - 1 if i + 1 < len(heads) else n
        add(tuple(t for _, t in stack), level, ln, nxt, tree_ends[i])
    if not out and any(x.strip() for x in lines):
        add((), 0, 1, n, n)
    return out


@dataclass(frozen=True)
class Parsed:
    sections: list[Section]
    lines: dict[int | None, list[str]]
    """The text of each unit (a PDF page, or ``None`` for a text file) split into lines once."""
    chars: int


_PARSED: OrderedDict[tuple[pd.FileKey, str], Parsed] = OrderedDict()
_PARSED_KEPT: Final = 32
_PARSED_CHARS: Final = 16_000_000
_parsed_now = 0


def _parsed(real: Path, rel: str, units: list[pd.Unit]) -> Parsed:
    """The sections and lines of a document, kept by file key (real path, size, times, file id) and
    project-relative path."""
    global _parsed_now
    try:
        key = (pd.file_key(real, real.stat()), rel)
    except OSError:
        return Parsed([], {}, 0)
    with pd.LOCK:
        hit = _PARSED.get(key)
        if hit is not None:
            _PARSED.move_to_end(key)
            return hit
    made = Parsed(
        sections_of(rel, real.suffix.lower(), units),
        {page: text.split("\n") for page, text in units},
        sum(len(t) for _, t in units),
    )
    with pd.LOCK:
        old = _PARSED.pop(key, None)
        if old is not None:
            _parsed_now -= old.chars
        _PARSED[key] = made
        _parsed_now += made.chars
        while len(_PARSED) > 1 and (len(_PARSED) > _PARSED_KEPT or _parsed_now > _PARSED_CHARS):
            _parsed_now -= _PARSED.popitem(last=False)[1].chars
    return made


# ---- selecting documents -------------------------------------------------------------------------------


MAX_WILDCARDS: Final = 8


def _seg_match(pat: str, name: str) -> bool:
    """``*`` and ``?`` inside one folder level; one backtrack point, so at most len(pat) * len(name) steps."""
    i = j = 0
    star = mark = -1
    while j < len(name):
        if i < len(pat) and pat[i] == "*":
            star, mark = i, j
            i += 1
        elif i < len(pat) and (pat[i] == "?" or pat[i] == name[j]):
            i += 1
            j += 1
        elif star >= 0:
            mark += 1
            j = mark
            i = star + 1
        else:
            return False
    while i < len(pat) and pat[i] == "*":
        i += 1
    return i == len(pat)


class Glob:
    """A glob over project-relative paths, matched without regular expressions (so no pattern can run
    away): ``*`` and ``?`` stay inside a folder, a whole ``**`` segment crosses folders; a glob with no
    ``/`` matches the file name in any folder. Case-insensitive."""

    def __init__(self, glob: str) -> None:
        if not glob or len(glob) > 200 or "\x00" in glob or "\\" in glob or ":" in glob:
            raise pd.DocPathError("glob: not a valid pattern")
        parts = glob.split("/")
        if ".." in parts or glob.startswith("/"):
            raise pd.DocPathError("glob: must be relative to the project folder, without ..")
        self.name_only = "/" not in glob
        segs = [x for x in parts if x not in ("", ".")]
        self.segs = ["**" if x == "**" else re.sub(r"\*+", "*", x).casefold() for x in segs]
        if (
            sum(x.count("*") + x.count("?") for x in self.segs if x != "**") + self.segs.count("**")
            > MAX_WILDCARDS
        ):
            raise pd.DocPathError(f"glob: at most {MAX_WILDCARDS} wildcards")
        if not self.segs:
            raise pd.DocPathError("glob: not a valid pattern")

    def fullmatch(self, path: str) -> bool:
        names = [x for x in path.casefold().split("/") if x]
        if self.name_only:
            return bool(names) and _seg_match(self.segs[0], names[-1])
        pat, i, j = self.segs, 0, 0
        star = mark = -1
        while j < len(names):
            if i < len(pat) and pat[i] == "**":
                star, mark = i, j
                i += 1
            elif i < len(pat) and _seg_match(pat[i], names[j]):
                i += 1
                j += 1
            elif star >= 0:
                mark += 1
                j = mark
                i = star + 1
            else:
                return False
        while i < len(pat) and pat[i] == "**":
            i += 1
        return i == len(pat)


def glob_regex(glob: str) -> Glob:
    """Kept for callers of the earlier name: a compiled glob with ``fullmatch``."""
    return Glob(glob)


def select(rows: list[JsonDict], kind: str | None, glob: str | None) -> list[JsonDict]:
    """The listed documents a ``kind`` and ``glob`` keep, in the order ``text``, ``datasheet``, ``figure``
    then path. Without ``kind``: text and datasheets."""
    if kind is not None and kind not in KINDS:
        raise pd.DocPathError(f"kind: one of {', '.join(KINDS)}")
    groups = DEFAULT_GROUPS if kind is None else pd.GROUPS if kind == "all" else (kind,)
    rx = Glob(glob) if glob else None
    keep = [r for r in rows if r["group"] in groups and (rx is None or rx.fullmatch(r["path"]))]
    return sorted(keep, key=lambda r: (pd.GROUPS.index(r["group"]), r["path"].casefold(), r["path"]))


# ---- views ---------------------------------------------------------------------------------------------


@dataclass
class View:
    key: str
    """Name of the rows list in the result."""
    head: JsonDict
    rows: list[JsonDict]
    state: str
    """Changes when what the rows come from changes (a cursor into stale rows is refused)."""
    limit: int = 200


def _state(*parts: Any) -> str:
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()


def _open(root: Path, raw: str) -> tuple[Path, str, list[pd.Unit], str | None]:
    """``(real path, canonical relative path, units, error)`` of a document the checks let through."""
    real = pd.resolve(root, raw)
    units, err = pd.read_units(real)
    return real, pd.canonical_rel(root, real), units, err


_DESCRIBED: OrderedDict[pd.FileKey, JsonDict] = OrderedDict()


def _describe(root: Path, row: JsonDict) -> JsonDict:
    """A listing row with the title and a short outline of a text document, from its first ``PREFIX_BYTES``
    only (never from, and never into, the text cache, so a listing leaves a PDF's extracted text alone and
    reads the same whatever was read before)."""
    out = dict(row)
    if row["group"] != "text" or not row["readable"] or row["kind"] == "html":
        return out
    try:
        real = pd.resolve(root, row["path"])
        key = pd.file_key(real, real.stat())
    except (pd.DocPathError, OSError):
        return out
    with pd.LOCK:
        hit = _DESCRIBED.get(key)
    if hit is None:
        try:
            with real.open("rb") as fh:
                data = fh.read(PREFIX_BYTES)
        except OSError:
            return out
        text = pd.normalize(data.decode("utf-8", errors="replace"))
        if len(data) == PREFIX_BYTES and "\n" in text:
            text = text.rsplit("\n", 1)[0]
        named = [s for s in sections_of(row["path"], real.suffix.lower(), [(None, text)]) if s.heading]
        hit = {}
        if named:
            hit["title"] = named[0].heading[-1][:80]
        top = [s for s in named if s.level <= 2]
        if len(top) > 1:
            hit["outline"] = [s.heading[-1][:60] for s in top[:OUTLINE_N]]
            if len(top) > OUTLINE_N:
                hit["outline_more"] = len(top) - OUTLINE_N
        with pd.LOCK:
            _DESCRIBED[key] = hit
            while len(_DESCRIBED) > 512:
                _DESCRIBED.popitem(last=False)
    out.update(hit)
    return out


def listing(root: Path, f: JsonDict, glob: str | None) -> View:
    all_rows, cut = pd.list_docs(root)
    rows = select(all_rows, f.get("kind"), glob)
    hidden: JsonDict = {}
    shown_ids = {r["path"] for r in rows}
    for r in all_rows:
        if r["path"] in shown_ids:
            continue
        h = hidden.setdefault(r["group"], {"count": 0, "bytes": 0})
        h["count"] += 1
        h["bytes"] += r["bytes"]
    head: JsonDict = {"root": root.name, "shown": len(rows)}
    if hidden:
        head["hidden"] = {g: hidden[g] for g in pd.GROUPS if g in hidden}
        head["hint"] = "kind=all lists everything; kind=figure only figures; path with * filters by path"
        guessed = sorted(r["path"] for r in all_rows if r["path"] not in shown_ids and r.get("guess"))
        if guessed:
            head["hidden_guesses"] = guessed[
                :10
            ]  # PDFs hidden only because of their name or a picture beside
    if f.get("kind") or glob:
        head["filter"] = {k: v for k, v in (("kind", f.get("kind")), ("glob", glob)) if v}
    if cut:
        head["truncated"] = True
    out = [_describe(root, r) for r in rows]
    return View("documents", head, out, _state("list", [(r["path"], r["bytes"]) for r in rows]), 200)


def _terms(query: str) -> list[str]:
    quoted = [" ".join(m.split()).casefold() for m in re.findall(r'"([^"]+)"', query)]
    rest = re.sub(r'"[^"]*"', " ", query).replace('"', " ")
    words = [_WORD_EDGE.sub("", w).casefold() for w in rest.split()]
    out: list[str] = []
    for t in quoted + words:
        if t and t not in out:
            out.append(t)
    return out[:MAX_TERMS]


def _snippet(lines: list[str], terms: list[str]) -> str:
    best, at = -1, 0
    for i, line in enumerate(lines):
        low = line.casefold()
        n = sum(t in low for t in terms)
        if n > best and n > 0:
            best, at = n, i
    if best < 0:
        at = next((i for i, x in enumerate(lines) if x.strip()), 0)
    text = " ".join(lines[at].split()) if lines else ""
    low = text.casefold()
    pos = min((low.find(t) for t in terms if t in low), default=0)
    a = max(0, pos - SNIPPET_CHARS // 3)
    cut = text[a : a + SNIPPET_CHARS]
    return ("..." if a else "") + cut + ("..." if a + SNIPPET_CHARS < len(text) else "")


def search(root: Path, rows: list[JsonDict], query: str) -> tuple[JsonDict, list[JsonDict], list[str]]:
    """``(head, hits, waiting)``: sections of the given listed documents that have the query's terms, and
    the PDFs it left for the budget (not extracted yet)."""
    terms = _terms(query)
    if not terms:
        raise pd.DocPathError("query: needs at least one word")
    phrase = " ".join(query.replace('"', " ").split()).casefold()
    deadline = time.monotonic() + SEARCH_BUDGET_S
    cands: list[tuple[int, int, str, int, JsonDict]] = []
    searched, skipped, waiting = 0, [], []
    for r in rows:
        if not r["readable"]:
            continue
        try:
            real = pd.resolve(root, r["path"])
        except pd.DocPathError:
            continue
        if (
            r["kind"] == "pdf"
            and not pd.units_cached(real)
            and deadline - time.monotonic() < pd.PDF_TIMEOUT_S
        ):
            skipped.append(r["path"])
            waiting.append(r["path"])
            continue
        units, err = pd.read_units(real)
        if err is not None:
            skipped.append(r["path"])
            continue
        searched += 1
        parsed = _parsed(real, pd.canonical_rel(root, real), units)
        for sec in parsed.sections:
            lines = parsed.lines.get(sec.page, [])[sec.start - 1 : sec.end]
            body = "\n".join(lines).casefold()
            flat = " ".join(body.split())
            htxt = " / ".join(sec.heading).casefold()
            hit = [t for t in terms if t in flat or t in htxt]
            if not hit:
                continue
            occ = sum(min(flat.count(t), 8) for t in hit)
            hh = sum(t in htxt for t in hit)
            score = 10 * len(hit) + occ + 4 * hh + (10 if len(terms) > 1 and phrase in flat else 0)
            row: JsonDict = {"id": sec.id, "path": r["path"], "heading": list(sec.heading)}
            row["lines"] = [sec.start, sec.end]
            if sec.page:
                row["page"] = sec.page
            row["snippet"] = _snippet(lines, terms)
            row["score"] = score
            cands.append((len(hit), score, r["path"], sec.start, row))
    need = len(terms) if any(c[0] == len(terms) for c in cands) else max(1, (len(terms) + 1) // 2)
    kept = [c for c in cands if c[0] >= need]
    kept.sort(key=lambda c: (-c[0], -c[1], c[2].casefold(), c[2], c[3]))
    hits = [c[4] for c in kept]
    head: JsonDict = {"query": query, "terms": terms, "match": "all" if need == len(terms) else "any"}
    head["documents_searched"] = searched
    if skipped:
        head["documents_unsearched"] = len(skipped)
        head["unsearched_note"] = "no text (not extracted or over budget); read them by path"
    head["hits_total"] = len(hits)
    if len(hits) > MAX_HITS:
        head["hits_cut"] = len(hits) - MAX_HITS
    return head, hits[:MAX_HITS], waiting


def _find_section(secs: list[Section], sid: str | None, heading: str | None) -> tuple[Section, list[Section]]:
    if sid is not None:
        for s in secs:
            if s.id == sid:
                return s, []
        raise pd.DocPathError("section: no such section (ids come from a search or a document's sections)")
    want = " ".join((heading or "").split()).casefold()
    tiers: list[list[Section]] = [[], [], []]
    for s in secs:
        if not s.heading:
            continue
        last = s.heading[-1].casefold()
        full = " / ".join(s.heading).casefold()
        if last == want or full == want:
            tiers[0].append(s)
        elif want in last:
            tiers[1].append(s)
        elif want in full:
            tiers[2].append(s)
    for t in tiers:
        if t:
            return t[0], t[1:]
    raise pd.DocPathError("heading: no section has that heading")


def read_section(root: Path, f: JsonDict) -> View:
    """A document's section as chunks (with the line each starts on), by id or by ``path`` and ``heading``."""
    sid, heading, path = f.get("id"), f.get("heading"), f.get("path")
    if sid is not None:
        if path is None:
            doc = sid.split(".", 1)[0]
            rows, _ = pd.list_docs(root)
            path = next((r["path"] for r in rows if doc_id(r["path"]) == doc), None)
            if path is None:
                raise pd.DocPathError("section: no such document")
    if path is None:
        raise pd.DocPathError("heading: needs path")
    real, rel, units, err = _open(root, str(path))
    head: JsonDict = {"path": rel, "kind": pd.kind_of(real)}
    if err is not None:
        head.update(readable=False, error=err)
        return View("chunks", head, [], _state("sec", rel, err))
    parsed = _parsed(real, rel, units)
    sec, others = _find_section(parsed.sections, sid, heading)
    head["section"] = {"id": sec.id, "heading": list(sec.heading), "lines": [sec.start, sec.tree_end]}
    if sec.page:
        head["section"]["page"] = sec.page
    if others:
        head["other_matches"] = [{"id": o.id, "heading": list(o.heading)} for o in others[:5]]
    chosen = "\n".join(parsed.lines.get(sec.page, [])[sec.start - 1 : sec.tree_end])
    chunks = pd.chunks_of(chosen, sec.page, sec.start)
    return View("chunks", head, chunks, _state("sec", rel, sec.id, pd.file_key(real, real.stat())))


def read_document(root: Path, f: JsonDict) -> View:
    """A document's text in chunks."""
    real, rel, units, err = _open(root, str(f["path"]))
    head: JsonDict = {"path": rel, "kind": pd.kind_of(real)}
    chunks: list[JsonDict] = []
    if err is not None:
        head.update(readable=False, error=err)
    else:
        for page, text in units:
            chunks += pd.chunks_of(text, page)
    return View("chunks", head, chunks, _state("doc", rel, pd.file_key(real, real.stat())))


_HITS: OrderedDict[str, tuple[JsonDict, list[JsonDict], tuple[str, ...]]] = OrderedDict()


def _has_text_now(root: Path, waiting: tuple[str, ...]) -> bool:
    """Whether a PDF a search left for the budget is extracted now (say after a read by path)."""
    for rel in waiting:
        try:
            if pd.units_cached(pd.resolve(root, rel)):
                return True
        except pd.DocPathError:
            continue
    return False


_SECTION_ID = re.compile(r"[0-9a-f]{6}\.(?:[0-9a-f]{6}|p[0-9]{1,5})")


def view(root: Path, f: JsonDict) -> View:
    """What a call shows, from its arguments: ``path`` (a file, or with ``*`` or ``?`` a glob over the
    listing), ``kind``, ``query``, ``section`` (an id from a search, or a heading of ``path``)."""
    for k in ARGS:
        if k in f and not isinstance(f[k], str):
            raise pd.DocPathError(f"{k}: must be a string")
    if f.get("query") and f.get("section"):
        raise pd.DocPathError("query: not together with section (search first, then read a hit's id)")
    if len(f.get("query", "")) > MAX_QUERY or len(f.get("section", "")) > MAX_SECTION_ARG:
        raise pd.DocPathError("query or section: too long")
    f = dict(f)
    glob = None
    if "*" in f.get("path", "") or "?" in f.get("path", ""):
        glob = f.pop("path")
    section = f.get("section")
    if section is not None:
        if _SECTION_ID.fullmatch(section):
            f["id"] = section
        else:
            f["heading"] = section
    if f.get("query"):
        rows, _ = pd.list_docs(root)
        if f.get("path"):
            pd.resolve(root, f["path"])
            want = f["path"].replace("\\", "/").casefold()
            scope = [r for r in rows if r["path"].casefold() == want]
        else:
            scope = select(rows, f.get("kind"), glob)
        sig: list[Any] = []
        for r in scope:
            try:
                sig.append((r["path"], pd.file_key(root / r["path"], (root / r["path"]).stat())))
            except OSError:
                sig.append((r["path"], None))
        base = _state("q", f["query"], sig)
        with pd.LOCK:
            done = _HITS.get(base)
        if done is not None and _has_text_now(root, done[2]):
            done = None  # a PDF it left for the budget has text now: search again
        if done is None:  # later pages of one search reuse its result instead of searching again
            head, hits, waiting = search(root, scope, f["query"])
            done = (head, hits, tuple(waiting))
            with pd.LOCK:
                _HITS[base] = done
                _HITS.move_to_end(base)
                while len(_HITS) > 8:
                    _HITS.popitem(last=False)
        # the documents it searched are part of what it shows: a new search expires an older cursor
        return View("hits", done[0], done[1], _state(base, done[2]), 20)
    if section is not None:
        return read_section(root, f)
    if f.get("path"):
        return read_document(root, f)
    return listing(root, f, glob)
