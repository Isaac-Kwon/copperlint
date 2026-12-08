"""The documents in a board's project folder, for the planner: list them and read their text, bounded.

Text formats are read as they are (HTML is stripped to text); a PDF goes through the same child-process
extractor the datasheet store uses, when ``pypdf`` is installed. Every path is relative to the project
folder; a path that leaves it (``..``, an absolute path, a symlink or junction anywhere on the way) is
refused, and backup folders, hidden folders and anything under a ``private`` folder are never listed or read.
Nothing is written and nothing leaves the machine.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any, Final

from copperlint.io import doc_extract
from copperlint.io.documents import PDF_NOT_INSTALLED, pdf_support_installed

JsonDict = dict[str, Any]
TEXT_EXT: Final = frozenset({".md", ".markdown", ".txt", ".rst", ".adoc", ".asciidoc"})
HTML_EXT: Final = frozenset({".html", ".htm"})
PDF_EXT: Final = frozenset({".pdf"})
IMAGE_EXT: Final = frozenset({".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".tif", ".tiff"})
FIGURE_DIRS: Final = frozenset({"figures", "figure", "figs", "fig", "images", "image", "imgs", "img"})
_FIGURE_NAME = re.compile(
    r"^(?:figures?|figs?|plots?|charts?|screenshots?)[\W_]*\d|^(?:figures?|figs?)[\W_]", re.I
)
_PLOT_PRODUCERS: Final = (b"Matplotlib", b"matplotlib")
MAX_TEXT_BYTES: Final = 5 * 1024 * 1024
MAX_PDF_BYTES: Final = 25 * 1024 * 1024
MAX_FILES: Final = 400
"""Documents (and, apart, figures) kept per listing."""
MAX_SCANNED: Final = 5000
"""Directory entries looked at per listing, documents or not."""
SCAN_BUDGET_S: Final = 2.0
LIST_TTL_S: Final = 10.0
_HIDDEN_SYSTEM: Final = 0x2 | 0x4
MAX_DEPTH: Final = 4
CHUNK_CHARS: Final = 2000
PDF_TIMEOUT_S: Final = 60.0
GROUPS: Final = ("text", "datasheet", "figure")
"""Listing groups, in the order they are shown."""
_SKIP_DIRS: Final = frozenset({"private", "copperlint", "node_modules", "__pycache__", ".git", ".history"})
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class DocPathError(ValueError):
    """The path is not a readable document of the project."""


def skipped_name(name: str) -> bool:
    """A folder or file that is never listed or read: hidden, backups, autosaves, ``private``, tool state."""
    low = name.lower()
    return (
        low != name.rstrip(". ").lower()
        or low.startswith((".", "_autosave", "~"))
        or low in _SKIP_DIRS
        or "backup" in low
        or low.endswith((".bak", ".tmp"))
    )


def _is_link(p: Path) -> bool:
    isj = getattr(os.path, "isjunction", None)
    return p.is_symlink() or bool(isj and isj(p))


def _hidden_attr(p: Path) -> bool:
    """A Windows file or folder with the HIDDEN or SYSTEM attribute (never true elsewhere)."""
    try:
        return bool(getattr(p.lstat(), "st_file_attributes", 0) & _HIDDEN_SYSTEM)
    except OSError:
        return True


def project_root(board: Path) -> Path:
    """The folder the documents are read from: the board's own folder, when it is a KiCad project (a
    ``.kicad_pro`` next to the board) and not a home, drive-root or shell folder that merely holds a board."""
    folder = board.parent
    real = Path(os.path.realpath(folder))
    if not any(p.suffix.lower() == ".kicad_pro" for p in folder.glob("*.kicad_pro")):
        raise DocPathError("the board folder is not a KiCad project (no .kicad_pro next to the board)")
    home = Path(os.path.realpath(Path.home()))
    banned = {home, *home.parents, Path(real.anchor)}
    banned |= {home / n for n in ("Desktop", "Documents", "Downloads", "Public", "OneDrive")}
    if os.path.normcase(str(real)) in {os.path.normcase(str(b)) for b in banned}:
        raise DocPathError("the board folder is a home, drive or shell folder, not a project folder")
    return folder


def kind_of(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        return "text"
    if ext in HTML_EXT:
        return "html"
    if ext in PDF_EXT:
        return "pdf"
    return None


def listed_kind(path: Path) -> str | None:
    """``kind_of`` plus ``image``: pictures are listed (as figures) but never read."""
    return kind_of(path) or ("image" if path.suffix.lower() in IMAGE_EXT else None)


def _plot_pdf(p: Path) -> bool:
    """A PDF written by a plotting library (a figure, not a datasheet): the producer is in its info dict."""
    try:
        with p.open("rb") as f:
            head = f.read(2048)
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 4096))
            tail = f.read()
    except OSError:
        return False
    return any(m in head or m in tail for m in _PLOT_PRODUCERS)


def _picture_beside(p: Path) -> bool:
    for e in (".png", ".svg", ".jpg"):
        q = p.with_suffix(e)
        if os.path.lexists(q) and not _is_link(q):
            return True
    return False


def group_of(rel: PurePosixPath, kind: str, p: Path) -> tuple[str, str | None]:
    """``(group, guess)``: ``text``, ``datasheet`` or ``figure``, from the path and the file alone (never from
    a cache, so a listing does not change after a read). Sure figures: pictures, anything in a figures or
    images folder, PDFs written by a plotting library. A PDF called like a figure or with a picture of the
    same name beside it is a figure too, but only a guess (``guess`` says which), so the listing names it."""
    if kind == "image" or any(part.casefold() in FIGURE_DIRS for part in rel.parts[:-1]):
        return "figure", None
    if kind != "pdf":
        return "text", None
    if _plot_pdf(p):
        return "figure", None
    if _FIGURE_NAME.match(rel.stem):
        return "figure", "name"
    if _picture_beside(p):
        return "figure", "picture"
    return "datasheet", None


class _Scan:
    def __init__(self) -> None:
        self.seen = 0
        self.deadline = time.monotonic() + SCAN_BUDGET_S
        self.cut = False

    def spent(self) -> bool:
        self.seen += 1
        if self.seen > MAX_SCANNED or time.monotonic() > self.deadline:
            self.cut = True
        return self.cut


def _walk(root: Path, rel: PurePosixPath, depth: int, scan: _Scan) -> Iterator[tuple[PurePosixPath, Path]]:
    try:
        entries = sorted(os.scandir(root / rel), key=lambda e: e.name.casefold())
    except OSError:
        return
    for e in entries:
        if scan.spent():
            return
        if skipped_name(e.name):
            continue
        p = Path(e.path)
        if _is_link(p) or _hidden_attr(p):
            continue
        sub = rel / e.name
        if e.is_dir(follow_symlinks=False):
            if depth < MAX_DEPTH:
                yield from _walk(root, sub, depth + 1, scan)
        elif e.is_file(follow_symlinks=False) and listed_kind(p) is not None:
            yield sub, p


_LISTINGS: dict[tuple[str, int, int], tuple[float, list[JsonDict], bool]] = {}


def list_docs(root: Path) -> tuple[list[JsonDict], bool]:
    """``(rows, truncated)``: each document as ``{path, kind, group, bytes, readable}`` (and ``note`` when it
    cannot be read). Sorted by path. A scan is bounded (entries and time), its result kept ``LIST_TTL_S``."""
    try:
        rst = root.stat()
    except OSError:
        return [], False
    key = (os.path.normcase(os.path.realpath(root)), rst.st_ino, rst.st_ctime_ns)
    now = time.monotonic()
    with LOCK:
        hit = _LISTINGS.get(key)
    if hit is not None and now - hit[0] < LIST_TTL_S:
        return hit[1], hit[2]
    rows: list[JsonDict] = []
    figures = 0
    scan = _Scan()
    for rel, p in _walk(root, PurePosixPath(), 0, scan):
        kind = listed_kind(p) or "text"
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_nlink > 1:  # before anything opens the file
            continue
        group, guess = group_of(rel, kind, p)
        if (figures if group == "figure" else len(rows) - figures) >= MAX_FILES:
            scan.cut = True
            continue
        row: JsonDict = {
            "path": rel.as_posix(),
            "kind": kind,
            "group": group,
            "bytes": st.st_size,
            "readable": True,
        }
        if guess is not None:
            row["guess"] = guess
        figures += group == "figure"
        if kind == "image":
            row.update(readable=False, note="a picture, not text")
        elif kind == "pdf" and not pdf_support_installed():
            row.update(readable=False, note=PDF_NOT_INSTALLED)
        elif st.st_size > (MAX_PDF_BYTES if kind == "pdf" else MAX_TEXT_BYTES):
            row.update(readable=False, note="too large to read")
        rows.append(row)
    with LOCK:
        _LISTINGS.clear()
        _LISTINGS[key] = (now, rows, scan.cut)
    return rows, scan.cut


def resolve(root: Path, raw: str) -> Path:
    """The file for a relative path of the project, or ``DocPathError``. Refused: ``..``, absolute and drive
    paths, ``:`` (streams), names ending in a dot or a space, links and junctions, hard-linked files, hidden
    or system entries, and anything whose real path (8.3 names expanded) is in a skipped folder."""
    if not raw or "\x00" in raw or ":" in raw:
        raise DocPathError("path is not valid")
    pure = PurePosixPath(raw.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise DocPathError("path must be relative to the project folder, without ..")
    cur = root
    for part in pure.parts:
        if part == "." or skipped_name(part):
            raise DocPathError("path is not a project document")
        cur = cur / part
        if _is_link(cur) or (cur.exists() and _hidden_attr(cur)):
            raise DocPathError("links and hidden entries are not read")
    realroot = Path(os.path.realpath(root))
    real = Path(os.path.realpath(cur))
    try:
        parts = real.relative_to(realroot).parts
    except ValueError:
        raise DocPathError("path leaves the project folder") from None
    if not parts or any(skipped_name(x) for x in parts):
        raise DocPathError("path is not a project document")
    if not real.is_file() or kind_of(real) is None:
        raise DocPathError("not a document of the project (list them first)")
    try:
        if real.stat().st_nlink > 1:
            raise DocPathError("hard-linked files are not read")
    except OSError as exc:
        raise DocPathError(f"cannot be read: {exc.strerror or 'error'}") from None
    return real


def normalize(text: str) -> str:
    """Text with one newline convention and no control characters."""
    return _CTRL.sub(" ", text.replace("\r\n", "\n").replace("\r", "\n"))


def chunks_of(text: str, page: int | None, first_line: int | None = None) -> list[JsonDict]:
    """Pieces of up to ``CHUNK_CHARS``; with ``first_line`` each also says the line (of the document, or of
    its page) it starts on."""
    out: list[JsonDict] = []
    buf: list[str] = []
    n = 0
    at = first_line or 1
    start = at

    def flush() -> None:
        nonlocal buf, n
        if buf:
            row: JsonDict = {"text": "\n".join(buf)}
            if page is not None:
                row["page"] = page
            if first_line is not None:
                row["line"] = start
            out.append(row)
            buf, n = [], 0

    for line in normalize(text).split("\n"):
        while len(line) > CHUNK_CHARS:
            flush()
            start = at
            buf.append(line[:CHUNK_CHARS])
            flush()
            line = line[CHUNK_CHARS:]
        if n + len(line) + 1 > CHUNK_CHARS:
            flush()
        if not buf:
            start = at
        buf.append(line)
        n += len(line) + 1
        at += 1
    flush()
    return [c for c in out if c["text"].strip()]


FileKey = tuple[str, int, int, int, int]
Unit = tuple[int | None, str]
"""One piece of a document's text: ``(page or None, normalized text)``."""
_TEXTS: OrderedDict[FileKey, tuple[list[Unit], str | None]] = OrderedDict()
_TEXTS_KEPT: Final = 24
_TEXTS_CHARS: Final = 16_000_000
_TEXTS_NOW = 0
"""Characters held in ``_TEXTS`` (kept as a running total)."""
LOCK: Final = threading.Lock()
"""Guards the caches of this module and of ``docsearch`` (held for cache reads and writes, never for an
extraction)."""


def file_key(path: Path, st: os.stat_result) -> FileKey:
    """What a cache entry is for: the real path and the size, times and file id, so a replaced file misses."""
    return os.path.normcase(str(path)), st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino


def canonical_rel(root: Path, real: Path) -> str:
    """The project-relative path of a resolved file, one spelling whatever the caller typed."""
    return real.relative_to(Path(os.path.realpath(root))).as_posix()


def units_cached(path: Path) -> bool:
    """Whether the text of this document is already extracted (so reading it again costs nothing)."""
    try:
        key = file_key(path, path.stat())
    except OSError:
        return False
    with LOCK:
        return key in _TEXTS


def _units_chars(out: tuple[list[Unit], str | None]) -> int:
    return sum(len(t) for _, t in out[0])


def read_units(path: Path) -> tuple[list[Unit], str | None]:
    """The text of a document as ``(units, error)``: one unit for a text or HTML file, one per page for a
    PDF. Kept by file key so the pages of one document, and a search, extract it once."""
    global _TEXTS_NOW
    try:
        st = path.stat()
    except OSError as exc:
        return [], f"cannot be read: {exc.strerror or 'error'}"
    key = file_key(path, st)
    with LOCK:
        hit = _TEXTS.get(key)
        if hit is not None:
            _TEXTS.move_to_end(key)
            return hit
    try:
        out = _read_units(path, st.st_size)
    except OSError as exc:
        return [], f"cannot be read: {exc.strerror or 'error'}"
    with LOCK:
        old = _TEXTS.pop(key, None)
        if old is not None:
            _TEXTS_NOW -= _units_chars(old)
        _TEXTS[key] = out
        _TEXTS_NOW += _units_chars(out)
        while len(_TEXTS) > 1 and (len(_TEXTS) > _TEXTS_KEPT or _TEXTS_NOW > _TEXTS_CHARS):
            _TEXTS_NOW -= _units_chars(_TEXTS.popitem(last=False)[1])
    return out


def read_chunks(path: Path) -> tuple[list[JsonDict], str | None]:
    """The text of a document as ``(chunks, error)``; each chunk is ``{text}`` (PDF: ``{page, text}``)."""
    units, err = read_units(path)
    out: list[JsonDict] = []
    for page, text in units:
        out += chunks_of(text, page)
    return out, err


def _read_units(path: Path, size: int) -> tuple[list[Unit], str | None]:
    kind = kind_of(path)
    if kind == "pdf":
        if not pdf_support_installed():
            return [], PDF_NOT_INSTALLED
        if size > MAX_PDF_BYTES:
            return [], "too large to read"
        try:
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-I", "-m", "copperlint.io.doc_extract", str(path)],
                capture_output=True,
                timeout=PDF_TIMEOUT_S,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            import json

            res = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        except (subprocess.TimeoutExpired, OSError, ValueError):
            return [], "the PDF text could not be extracted"
        if proc.returncode != 0 or not isinstance(res, dict) or not isinstance(res.get("pages"), list):
            msg = res.get("message") if isinstance(res, dict) else None
            return [], str(msg or "the PDF text could not be extracted")[:200]
        return [(i, normalize(str(pg))) for i, pg in enumerate(res["pages"], 1)], None
    if size > MAX_TEXT_BYTES:
        return [], "too large to read"
    data = path.read_bytes()
    if kind == "html":
        return [(None, normalize("\n".join(doc_extract.html_pages(data))))], None
    return [(None, normalize(data.decode("utf-8", errors="replace")))], None
