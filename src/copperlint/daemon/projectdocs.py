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
        low.startswith((".", "_autosave", "~"))
        or low in _SKIP_DIRS
        or "backup" in low
        or low.endswith((".bak", ".tmp"))
    )


def _is_link(p: Path) -> bool:
    isj = getattr(os.path, "isjunction", None)
    return p.is_symlink() or bool(isj and isj(p))


def kind_of(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        return "text"
    if ext in HTML_EXT:
        return "html"
    if ext in PDF_EXT:
        return "pdf"
    return None


def _walk(root: Path, rel: PurePosixPath, depth: int) -> Iterator[tuple[PurePosixPath, Path]]:
    try:
        entries = sorted(os.scandir(root / rel), key=lambda e: e.name.casefold())
    except OSError:
        return
    for e in entries:
        if skipped_name(e.name):
            continue
        p = Path(e.path)
        if _is_link(p):
            continue
        sub = rel / e.name
        if e.is_dir(follow_symlinks=False):
            if depth < MAX_DEPTH:
                yield from _walk(root, sub, depth + 1)
        elif e.is_file(follow_symlinks=False) and kind_of(p) is not None:
            yield sub, p


def list_docs(root: Path) -> tuple[list[JsonDict], bool]:
    """``(rows, truncated)``: each document as ``{path, kind, bytes, readable}`` (and ``note`` when it cannot
    be read). Sorted by path."""
    rows: list[JsonDict] = []
    more = False
    for rel, p in _walk(root, PurePosixPath(), 0):
        if len(rows) >= MAX_FILES:
            more = True
            break
        kind = kind_of(p) or "text"
        try:
            size = p.stat().st_size
        except OSError:
            continue
        row: JsonDict = {"path": rel.as_posix(), "kind": kind, "bytes": size, "readable": True}
        if kind == "pdf" and not pdf_support_installed():
            row.update(readable=False, note=PDF_NOT_INSTALLED)
        elif size > (MAX_PDF_BYTES if kind == "pdf" else MAX_TEXT_BYTES):
            row.update(readable=False, note="too large to read")
        rows.append(row)
    return rows, more


def resolve(root: Path, raw: str) -> Path:
    """The file for a relative path of the project, or ``DocPathError``."""
    if not raw or "\x00" in raw or "\\" in raw and ":" in raw:
        raise DocPathError("path is not valid")
    pure = PurePosixPath(raw.replace("\\", "/"))
    if pure.is_absolute() or re.match(r"^[A-Za-z]:", raw) or ".." in pure.parts or not pure.parts:
        raise DocPathError("path must be relative to the project folder, without ..")
    cur = root
    for part in pure.parts:
        if part == "." or skipped_name(part):
            raise DocPathError("path is not a project document")
        cur = cur / part
        if _is_link(cur):
            raise DocPathError("symbolic links are not followed")
    real = Path(os.path.realpath(cur))
    try:
        real.relative_to(Path(os.path.realpath(root)))
    except ValueError:
        raise DocPathError("path leaves the project folder") from None
    if not cur.is_file() or kind_of(cur) is None:
        raise DocPathError("not a document of the project (list them first)")
    return cur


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


def read_chunks(path: Path) -> tuple[list[JsonDict], str | None]:
    """The text of a document as ``(chunks, error)``; each chunk is ``{text}`` (PDF: ``{page, text}``)."""
    kind = kind_of(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        return [], f"cannot be read: {exc}"
    if kind == "pdf":
        if not pdf_support_installed():
            return [], PDF_NOT_INSTALLED
        if size > MAX_PDF_BYTES:
            return [], "too large to read"
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-m", "copperlint.io.doc_extract", str(path)],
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
