"""Text extraction for stored documents, run as a child process:
``python -I -m copperlint.io.doc_extract FILE``.

Documents are untrusted input, so the parent (``copperlint.io.documents``) runs this with a time limit and
reads one JSON object from stdout: ``{"kind", "extractor", "pages": [...]}`` on success or ``{"error": code,
"message": text}`` with a non-zero exit status. Error codes: ``extractor_unavailable`` (pypdf is not
installed), ``encrypted``, ``unreadable``, ``too_many_pages``, ``unsupported``.
"""

from __future__ import annotations

import json
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

MAX_PAGES = 600
_BLOCK = frozenset(
    "address article aside blockquote br dd div dl dt fieldset figcaption figure footer form "
    "h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section table td th tr ul".split()
)
_SKIP = frozenset({"script", "style"})


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self.skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def sniff(data: bytes) -> str | None:
    """``pdf``, ``html`` or ``None`` by content."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    return "html" if head.startswith(b"<") else None


def html_pages(data: bytes) -> list[str]:
    parser = _Text()
    parser.feed(data.decode("utf-8", errors="replace"))
    parser.close()
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return ["\n".join(line for line in lines if line)]


def pdf_pages(path: Path) -> list[str]:
    import pypdf  # raises ImportError when the optional extra is missing

    reader = pypdf.PdfReader(str(path))
    if reader.is_encrypted and not reader.decrypt(""):
        raise PermissionError("encrypted")
    if len(reader.pages) > MAX_PAGES:
        raise OverflowError("too_many_pages")
    return [page.extract_text() or "" for page in reader.pages]


def extract(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    kind = sniff(data)
    if kind == "html":
        return {"kind": "html", "extractor": "html.parser", "pages": html_pages(data)}
    if kind == "pdf":
        import pypdf

        return {"kind": "pdf", "extractor": f"pypdf {pypdf.__version__}", "pages": pdf_pages(path)}
    raise ValueError("unsupported")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(json.dumps({"error": "unsupported", "message": "usage: doc_extract FILE"}))
        return 2
    try:
        out = extract(Path(argv[1]))
    except ImportError:
        print(
            json.dumps(
                {
                    "error": "extractor_unavailable",
                    "message": "pdf support not installed (pip install copperlint[documents])",
                }
            )
        )
        return 3
    except PermissionError:
        print(json.dumps({"error": "encrypted", "message": "the PDF is encrypted"}))
        return 4
    except OverflowError:
        print(json.dumps({"error": "too_many_pages", "message": f"more than {MAX_PAGES} pages"}))
        return 5
    except ValueError:
        print(json.dumps({"error": "unsupported", "message": "not a PDF or HTML document"}))
        return 6
    except Exception as exc:  # corrupt input: any parser failure is "unreadable"
        print(json.dumps({"error": "unreadable", "message": f"{type(exc).__name__}: {exc}"[:300]}))
        return 7
    # bytes, not text: under ``-I`` on Windows stdout is the console code page, which cannot hold every
    # character of a document; the parent reads UTF-8
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
