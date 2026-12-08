"""The local document store and the child-process text extractor (all offline, synthetic documents)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from support.mkpdf import SAMPLE_PAGES, make_pdf

from copperlint.intent.evidence import verify_citation
from copperlint.io.doc_extract import sniff
from copperlint.io.documents import DocStore, DocumentError, pdf_support_installed

QUOTE = "Place C1 within 2 mm of pin VIN."
HTML = b"<html><head><style>p{color:red}</style><script>var x = 'Place C1 within 9 mm';</script></head>" + (
    b"<body><h1>Layout</h1><p>Place C1 within 2 mm of pin VIN.</p></body></html>"
)


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


@pytest.fixture
def store(tmp_path: Path) -> DocStore:
    return DocStore(tmp_path / "store", timeout_s=60)


needs_pypdf = pytest.mark.skipif(not pdf_support_installed(), reason="pypdf not installed")


@needs_pypdf
def test_pdf_found_on_page_two(store: DocStore, tmp_path: Path) -> None:
    info = store.register_file(write(tmp_path, "a.pdf", make_pdf(SAMPLE_PAGES)), mpn="TPS62130")
    assert info.kind == "pdf" and info.doc.startswith("sha256:")
    text = store.text(info.doc)
    assert text is not None and text.error is None and len(text.pages) == 3
    c = verify_citation(
        {"doc": info.doc, "page": 2, "quote": QUOTE}, text, unit="mm", value=2.0, stricter="lower"
    )
    assert (c.status, c.found_pages, c.value_check, c.direction_check) == ("found", (2,), "match", "match")


@needs_pypdf
def test_pdf_quote_spanning_pages_reports_the_first(store: DocStore, tmp_path: Path) -> None:
    info = store.register_file(write(tmp_path, "a.pdf", make_pdf(SAMPLE_PAGES)))
    text = store.text(info.doc)
    quote = "traces short and wide so the switching noise stays low"
    assert verify_citation({"doc": info.doc, "page": 2, "quote": quote}, text).status == "found"
    other = verify_citation({"doc": info.doc, "page": 3, "quote": quote}, text)
    assert other.status == "found_other_page" and other.found_pages == (2,)


@needs_pypdf
def test_pdf_changed_number_and_wrong_page(store: DocStore, tmp_path: Path) -> None:
    info = store.register_file(write(tmp_path, "a.pdf", make_pdf(SAMPLE_PAGES)))
    text = store.text(info.doc)
    assert (
        verify_citation({"doc": info.doc, "page": 2, "quote": QUOTE.replace("2 mm", "2.5 mm")}, text).status
        == "not_found"
    )
    assert verify_citation({"doc": info.doc, "page": 1, "quote": QUOTE}, text).status == "found_other_page"


def test_html_document_text_has_no_pages_and_skips_scripts(store: DocStore, tmp_path: Path) -> None:
    info = store.register_file(write(tmp_path, "a.html", HTML))
    text = store.text(info.doc)
    assert text is not None and not text.paged and len(text.pages) == 1
    assert "9 mm" not in text.pages[0] and "color" not in text.pages[0]
    assert verify_citation({"doc": info.doc, "quote": QUOTE}, text).status == "found"


def test_same_bytes_are_stored_once(store: DocStore, tmp_path: Path) -> None:
    a = store.register_file(write(tmp_path, "a.html", HTML))
    b = store.register_file(write(tmp_path, "copy.html", HTML), mpn="X")
    assert a.doc == b.doc and len(store.records()) == 1
    assert len(list(store.root.glob("*.html"))) == 1
    assert store.info(a.doc) == a


def test_document_id_is_the_hash_of_the_bytes(store: DocStore, tmp_path: Path) -> None:
    import hashlib

    info = store.register_file(write(tmp_path, "a.html", HTML), url="https://example.com/ds.html")
    assert info.doc == "sha256:" + hashlib.sha256(HTML).hexdigest()
    assert store.by_url("https://example.com/ds.html") == info
    assert store.by_url("https://example.com/other") is None


def test_text_cache_is_written_and_used(store: DocStore, tmp_path: Path) -> None:
    info = store.register_file(write(tmp_path, "a.html", HTML))
    cache = store.root / f"{info.doc.removeprefix('sha256:')}.text.json"
    body = json.loads(cache.read_text(encoding="utf-8"))
    assert body["schema"] == "copperlint/doc-text@0" and body["doc"] == info.doc
    broken = DocStore(store.root, extractor=[sys.executable, "-c", "raise SystemExit(9)"])
    text = broken.text(info.doc)  # served from the cache: the broken extractor is never run
    assert text is not None and text.error is None


def test_unknown_document_and_unsupported_file(store: DocStore, tmp_path: Path) -> None:
    assert store.text("sha256:" + "0" * 64) is None
    assert store.text("not-a-hash") is None
    with pytest.raises(DocumentError):
        store.register_file(write(tmp_path, "a.txt", b"plain text"))
    assert sniff(b"%PDF-1.7") == "pdf" and sniff(b"\xef\xbb\xbf  <html>") == "html"


def test_corrupt_pdf_is_unreadable_not_a_crash(store: DocStore, tmp_path: Path) -> None:
    info = store.register_file(write(tmp_path, "bad.pdf", b"%PDF-1.4\nthis is not a pdf at all"))
    text = store.text(info.doc)
    assert text is not None and text.error is not None and not text.pages
    c = verify_citation({"doc": info.doc, "page": 1, "quote": QUOTE}, text)
    assert c.status == "unreadable"
    assert not list(store.root.glob("*.text.json"))  # failures are not cached


def test_extraction_timeout_is_unreadable(tmp_path: Path) -> None:
    slow = DocStore(
        tmp_path / "store",
        extractor=[sys.executable, "-c", "import time; time.sleep(30)"],
        timeout_s=0.5,
    )
    info = slow.register_file(write(tmp_path, "a.html", HTML))
    text = slow.text(info.doc)
    assert text is not None and text.error == "timeout"
    assert verify_citation({"doc": info.doc, "quote": QUOTE}, text).status == "unreadable"


def test_missing_pypdf_gives_a_clear_result(tmp_path: Path) -> None:
    no_pypdf = [
        sys.executable,
        "-I",
        "-c",
        "import sys; sys.modules['pypdf'] = None; from copperlint.io.doc_extract import main; "
        "sys.exit(main(['x', sys.argv[1]]))",
    ]
    st = DocStore(tmp_path / "store", extractor=no_pypdf, timeout_s=60)
    info = st.register_file(write(tmp_path, "a.pdf", make_pdf(SAMPLE_PAGES)))
    text = st.text(info.doc)
    assert text is not None and text.error == "extractor_unavailable"
    assert "pdf support not installed" in text.extractor
    assert verify_citation({"doc": info.doc, "page": 2, "quote": QUOTE}, text).status == "unreadable"
    assert st.records()[0].doc == info.doc  # the file is still registered


def test_store_root_follows_the_data_dir(tmp_path: Path) -> None:
    st = DocStore.from_env(
        {"COPPERLINT_DATA_DIR": str(tmp_path / "data"), "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    )
    assert st.root == tmp_path / "data" / "documents"
