"""``copperlint documents`` and ``copperlint constraints``: round trips on a committed board with a locally
generated document (no network), deterministic output, refusal of fetching."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from golden_slices import committed_boards
from support.mkpdf import SAMPLE_PAGES, make_pdf

from copperlint.cli import main
from copperlint.io.documents import pdf_support_installed

QUOTE = "Place C1 within 2 mm of pin VIN."
HTML = (
    b"<html><body><h1>Layout</h1><p>Keep the 22 pF loading capacitor within 3 mm of the crystal pin.</p>"
    b"</body></html>"
)
HTML_QUOTE = "Keep the 22 pF loading capacitor within 3 mm of the crystal pin."
URL = "https://example.invalid/rj45.pdf"


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("COPPERLINT_DATA_DIR", "COPPERLINT_RUN_DIR", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(k, str(tmp_path / "env" / k))
    monkeypatch.delenv("COPPERLINT_AGENT", raising=False)


@pytest.fixture
def board(tmp_path: Path) -> Path:
    """A copy of the n0183to2k board whose J4 carries an MPN and a Datasheet URL."""
    text = committed_boards()["n0183to2k"].read_text(encoding="utf-8")
    at = text.index('(property "Reference" "J4"')
    ds = text.index('(property "Datasheet" ""', at)
    text = text[:ds] + f'(property "MPN" "RJ45-X1")\n\t\t(property "Datasheet" "{URL}"' + text[ds + 24 :]
    out = tmp_path / "board" / "b.kicad_pcb"
    out.parent.mkdir()
    out.write_text(text, encoding="utf-8")
    return out


def run(capsys: pytest.CaptureFixture[str], *args: object) -> tuple[int, str, str]:
    code = main([str(a) for a in args])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def add_html(tmp_path: Path, capsys: pytest.CaptureFixture[str], mpn: str = "RJ45-X1") -> str:
    f = tmp_path / "ds.html"
    f.write_bytes(HTML)
    code, out, _ = run(capsys, "documents", "add", f, "--mpn", mpn)
    assert code == 0
    return out.strip()


def test_add_prints_the_hash_and_is_idempotent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import hashlib

    doc = add_html(tmp_path, capsys)
    assert doc == "sha256:" + hashlib.sha256(HTML).hexdigest()
    assert add_html(tmp_path, capsys) == doc
    code, out, _ = run(capsys, "documents", "list", "--json")
    assert code == 0 and [r["doc"] for r in json.loads(out)] == [doc]


def test_add_refuses_other_content(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "x.bin"
    f.write_bytes(b"\x00\x01binary")
    code, _, err = run(capsys, "documents", "add", f)
    assert code == 2 and "not a PDF or HTML" in err


def test_missing_then_registered(board: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "documents", "missing", "--board", board, "--strict")
    assert code == 1 and "RJ45-X1" in out and "missing" in out
    doc = add_html(tmp_path, capsys)
    code, out, _ = run(capsys, "documents", "missing", "--board", board, "--strict", "--json")
    rows = json.loads(out)
    j4 = [r for r in rows if r["mpn"] == "RJ45-X1"]
    assert j4 and all(r["status"] == "have" for r in j4)
    assert j4[0]["refs"] == ["J4"] and j4[0]["docs"] == [doc] and j4[0]["datasheet"] == URL


def test_outputs_are_deterministic(board: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    add_html(tmp_path, capsys)
    first = [run(capsys, "documents", *a)[1] for a in (("list",), ("missing", "--board", str(board)))]
    second = [run(capsys, "documents", *a)[1] for a in (("list",), ("missing", "--board", str(board)))]
    assert first == second


def test_show_pages_and_find(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    doc = add_html(tmp_path, capsys)
    code, out, _ = run(capsys, "documents", "show", doc, "--find", "crystal")
    assert code == 0 and "1 matching lines" in out
    code, out, _ = run(capsys, "documents", "show", doc, "--find", "nothing here")
    assert code == 1
    code, _, err = run(capsys, "documents", "show", "sha256:" + "0" * 64)
    assert code == 2 and "not in the store" in err


@pytest.mark.skipif(not pdf_support_installed(), reason="pypdf not installed")
def test_pdf_show_page(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "a.pdf"
    f.write_bytes(make_pdf(SAMPLE_PAGES))
    doc = run(capsys, "documents", "add", f, "--mpn", "TPS62130")[1].strip()
    code, out, _ = run(capsys, "documents", "show", doc, "--pages", "2")
    assert code == 0 and "page 2" in out and QUOTE in " ".join(out.split())


def test_fetch_is_refused_without_a_request(
    board: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    code, out, err = run(capsys, "documents", "fetch", "--board", board)
    assert code == 2 and out == ""
    assert "documents.fetch" in err and "never" in err and "documents add" in err
    code, _, err = run(capsys, "documents", "log")
    assert code == 0


def test_fetch_gates_name_the_closed_one(board: Path) -> None:
    from copperlint.io.doc_fetch import FetchRefused, check_fetch
    from copperlint.io.kicad_file.reader import load_board

    static = load_board(board).static
    with pytest.raises(FetchRefused) as e1:
        check_fetch("never", {}, static, URL)
    assert e1.value.code == "documents_not_allowed" and "documents.fetch" in e1.value.message
    with pytest.raises(FetchRefused) as e2:
        check_fetch("per_project", {}, static, URL)
    assert "opted in" in e2.value.message
    optin = {"project": {"documents": {"fetch": "allow"}}}
    with pytest.raises(FetchRefused) as e3:
        check_fetch("per_project", optin, static, "https://elsewhere.invalid/x.pdf")
    assert e3.value.code == "url_not_on_board"
    with pytest.raises(FetchRefused) as e4:
        check_fetch("per_project", optin, static, URL)
    assert e4.value.code == "not_available"


def test_config_default_is_never() -> None:
    from copperlint.daemon.runtime import Config, load_config

    assert Config().documents_fetch == "never"
    assert load_config(None).documents_fetch == "never"


def test_constraints_add_verify_cited_round_trip(
    board: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doc = add_html(tmp_path, capsys)
    intent = board.parent / "intent.yaml"
    args = [
        "constraints", "add", "--board", board, "--intent", intent, "--rule", "PROX-DECAP",
        "--param", "max_distance_mm", "--value", "3", "--part", "C1", "--doc", doc, "--quote", HTML_QUOTE,
    ]  # fmt: skip
    code, out, err = run(capsys, *args)
    assert code == 0, err
    assert "proposed limits/" in out
    text = intent.read_text(encoding="utf-8")
    assert "status: proposed" in text and "bound:" in text and "by: human" in text
    # the same entry id again is refused
    assert run(capsys, *args)[0] == 2

    code, out, _ = run(capsys, "constraints", "verify", "--intent", intent, "--board", board)
    assert code == 0 and "found" in out and "1 citations, 0 not found" in out
    code, out, _ = run(capsys, "documents", "cited", "--intent", intent, "--board", board)
    assert code == 0 and doc in out and "limits/PROX-DECAP_max_distance_mm_C1" in out
    code, out, _ = run(capsys, "documents", "cited", "--intent", intent, "--json")
    assert json.loads(out)[0]["in_store"] is True


def test_verify_exits_1_on_a_bad_quote(
    board: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doc = add_html(tmp_path, capsys)
    intent = board.parent / "intent.yaml"
    code, _, err = run(
        capsys, "constraints", "add", "--board", board, "--intent", intent, "--rule", "PROX-DECAP",
        "--param", "max_distance_mm", "--value", "3", "--part", "C1", "--doc", doc,
        "--quote", "This sentence is not in the document at all.",
    )  # fmt: skip
    assert code == 0, err
    code, out, _ = run(capsys, "constraints", "verify", "--intent", intent)
    assert code == 1 and "not_found" in out


def test_add_with_approve_logs_and_refuses_tool_names(
    board: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doc = add_html(tmp_path, capsys)
    intent = board.parent / "intent.yaml"
    base = [
        "constraints", "add", "--board", board, "--intent", intent, "--rule", "PROX-DECAP",
        "--param", "max_distance_mm", "--value", "3", "--part", "C1", "--doc", doc, "--quote", HTML_QUOTE,
    ]  # fmt: skip
    code, _, err = run(capsys, *base, "--approve", "--by", "claude")
    assert code == 2 and "person" in err and not intent.exists()
    code, out, err = run(capsys, *base, "--approve", "--by", "Jane Doe")
    assert code == 0, err
    assert "approved limits/" in out
    assert "status: approved" in intent.read_text(encoding="utf-8")
    assert intent.with_suffix(".approvals.jsonl").is_file()


def test_the_board_is_never_written(board: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = board.read_bytes()
    doc = add_html(tmp_path, capsys)
    run(capsys, "documents", "missing", "--board", board)
    run(
        capsys, "constraints", "add", "--board", board, "--rule", "PROX-DECAP", "--param", "max_distance_mm",
        "--value", "3", "--part", "C1", "--doc", doc, "--quote", HTML_QUOTE, "--approve", "--by", "Jane Doe",
    )  # fmt: skip
    assert board.read_bytes() == before
    assert (board.parent / "copperlint" / "design_intent.yaml").is_file()


def test_facts_carry_mpn_and_datasheet(board: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "facts", board)
    assert code == 0
    comps = {c["ref"]: c for c in json.loads(out)["components"]}
    assert comps["J4"]["mpn"] == "RJ45-X1" and comps["J4"]["datasheet"] == URL
    assert "mpn" not in comps["R1"] and "datasheet" not in comps["R1"]
