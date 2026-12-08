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
MAX_TEXT_BYTES: Final = 5 * 1024 * 1024
MAX_PDF_BYTES: Final = 25 * 1024 * 1024
MAX_FILES: Final = 400
MAX_SCANNED: Final = 5000
"""Directory entries looked at per listing, documents or not."""
SCAN_BUDGET_S: Final = 2.0
LIST_TTL_S: Final = 10.0
_HIDDEN_SYSTEM: Final = 0x2 | 0x4
MAX_DEPTH: Final = 4
CHUNK_CHARS: Final = 2000
PDF_TIMEOUT_S: Final = 60.0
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
        elif e.is_file(follow_symlinks=False) and kind_of(p) is not None:
            yield sub, p


_LISTINGS: dict[str, tuple[float, list[JsonDict], bool]] = {}


def list_docs(root: Path) -> tuple[list[JsonDict], bool]:
    """``(rows, truncated)``: each document as ``{path, kind, bytes, readable}`` (and ``note`` when it cannot
    be read). Sorted by path. A scan is bounded (entries and time) and its result kept for ``LIST_TTL_S``."""
    key = os.path.normcase(str(root))
    hit = _LISTINGS.get(key)
    now = time.monotonic()
    if hit is not None and now - hit[0] < LIST_TTL_S:
        return hit[1], hit[2]
    rows: list[JsonDict] = []
    scan = _Scan()
    for rel, p in _walk(root, PurePosixPath(), 0, scan):
        if len(rows) >= MAX_FILES:
            scan.cut = True
            break
        kind = kind_of(p) or "text"
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_nlink > 1:
            continue
        row: JsonDict = {"path": rel.as_posix(), "kind": kind, "bytes": st.st_size, "readable": True}
        if kind == "pdf" and not pdf_support_installed():
            row.update(readable=False, note=PDF_NOT_INSTALLED)
        elif st.st_size > (MAX_PDF_BYTES if kind == "pdf" else MAX_TEXT_BYTES):
            row.update(readable=False, note="too large to read")
        rows.append(row)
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


def _chunks(text: str, page: int | None) -> list[JsonDict]:
    out: list[JsonDict] = []
    buf: list[str] = []
    n = 0

    def flush() -> None:
        nonlocal buf, n
        if buf:
            row: JsonDict = {"text": "\n".join(buf)}
            if page is not None:
                row["page"] = page
            out.append(row)
            buf, n = [], 0

    for line in _CTRL.sub(" ", text.replace("\r\n", "\n").replace("\r", "\n")).split("\n"):
        while len(line) > CHUNK_CHARS:
            flush()
            buf.append(line[:CHUNK_CHARS])
            flush()
            line = line[CHUNK_CHARS:]
        if n + len(line) + 1 > CHUNK_CHARS:
            flush()
        buf.append(line)
        n += len(line) + 1
    flush()
    return [c for c in out if c["text"].strip()]


_TEXTS: OrderedDict[tuple[str, int, int], tuple[list[JsonDict], str | None]] = OrderedDict()
_TEXTS_KEPT: Final = 8


def read_chunks(path: Path) -> tuple[list[JsonDict], str | None]:
    """The text of a document as ``(chunks, error)``; each chunk is ``{text}`` (PDF: ``{page, text}``).
    Kept by ``(path, size, mtime)`` so the pages of one document extract it once."""
    try:
        st = path.stat()
    except OSError as exc:
        return [], f"cannot be read: {exc.strerror or 'error'}"
    key = (os.path.normcase(str(path)), st.st_size, st.st_mtime_ns)
    hit = _TEXTS.get(key)
    if hit is not None:
        _TEXTS.move_to_end(key)
        return hit
    try:
        out = _read_chunks(path, st.st_size)
    except OSError as exc:
        return [], f"cannot be read: {exc.strerror or 'error'}"
    _TEXTS[key] = out
    while len(_TEXTS) > _TEXTS_KEPT:
        _TEXTS.popitem(last=False)
    return out


def _read_chunks(path: Path, size: int) -> tuple[list[JsonDict], str | None]:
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
        out: list[JsonDict] = []
        for i, pg in enumerate(res["pages"], 1):
            out += _chunks(str(pg), i)
        return out, None
    if size > MAX_TEXT_BYTES:
        return [], "too large to read"
    data = path.read_bytes()
    if kind == "html":
        return _chunks("\n".join(doc_extract.html_pages(data)), None), None
    return _chunks(data.decode("utf-8", errors="replace"), None), None
