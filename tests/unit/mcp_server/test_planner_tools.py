"""The planner MCP tools over the real offline board session: round trips on a committed board with a locally
generated document (no network), refusals (approved entries, missing citations, fetching), determinism."""

from __future__ import annotations

import http.client
import json
import secrets
import urllib.request
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from board_support import board as synthetic_board
from board_support import part as synthetic_part
from conftest import McpClient
from golden_slices import committed_boards
from support.mkpdf import SAMPLE_PAGES, make_pdf

from copperlint.daemon import planner
from copperlint.daemon.board import create_session
from copperlint.daemon.runtime import Config, Paths
from copperlint.daemon.server import DaemonServer
from copperlint.daemon.service import Daemon
from copperlint.intent.lint import dumps_intent, loads_intent
from copperlint.io.documents import DocStore, pdf_support_installed
from copperlint.mcp import schemas

URL = "https://example.invalid/rj45.pdf"
HTML = (
    b"<html><body><h1>Layout</h1><p>Keep the 22 pF loading capacitor within 3 mm of the crystal pin.</p>"
    b"</body></html>"
)
ADC_PADS = [
    ("1", "AIN0", "/AIN0"),
    ("2", "AIN1", "/AIN1"),
    ("3", "REFP", "/VREF"),
    ("4", "AGND", "GNDA"),
    ("5", "DGND", "GNDD"),
    ("6", "SCLK", "/SCLK"),
    ("7", "DOUT", "/DOUT"),
    ("8", "~{CS}", "/CS"),
    ("9", "CLKIN", "/MCLK"),
    ("10", "AVDD", "+5V"),
]
QUOTE = "Keep the 22 pF loading capacitor within 3 mm of the crystal pin."
PDF_QUOTE = "Place C1 within 2 mm of pin VIN."


@dataclass
class Ctx:
    c: McpClient
    sid: str
    board: Path
    store: DocStore
    intent: Path


def make_ctx(tmp_path: Path, board_text: str, intent_text: str | None = None) -> Generator[Ctx, None, None]:
    board = tmp_path / "board" / "b.kicad_pcb"
    board.parent.mkdir()
    board.write_text(board_text, encoding="utf-8")
    if intent_text is not None:
        (board.parent / "copperlint").mkdir()
        (board.parent / "copperlint" / "design_intent.yaml").write_text(intent_text, encoding="utf-8")
    paths = Paths(tmp_path / "run", tmp_path / "data", tmp_path / "config.toml")
    daemon = Daemon(paths, Config(), instance_id=secrets.token_hex(4), session_factory=create_session)
    token = secrets.token_urlsafe(32)
    server = DaemonServer(daemon, token)
    thread = server.start_in_thread()
    client = McpClient(server.port, token)
    client.initialize()
    sid = client.ok("open_session", mode="offline", board_path=str(board))["session"]
    try:
        yield Ctx(
            client,
            sid,
            board,
            DocStore(paths.data_dir / "documents"),
            board.parent / "copperlint" / "design_intent.yaml",
        )
    finally:
        daemon.request_shutdown()
        thread.join(15)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(planner, "NOW", lambda: datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC))


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[Ctx]:
    """The n0183to2k board with an MPN and a Datasheet URL on J4."""
    text = committed_boards()["n0183to2k"].read_text(encoding="utf-8")
    at = text.index('(property "Reference" "J4"')
    ds = text.index('(property "Datasheet" ""', at)
    text = text[:ds] + f'(property "MPN" "RJ45-X1")\n\t\t(property "Datasheet" "{URL}"' + text[ds + 24 :]
    yield from make_ctx(tmp_path, text)


def add_html(x: Ctx, tmp_path: Path, mpn: str = "RJ45-X1") -> str:
    f = tmp_path / "ds.html"
    f.write_bytes(HTML)
    return x.store.register_file(f, mpn=mpn).doc


def get(x: Ctx, kind: str, **kw: Any) -> dict[str, Any]:
    return x.c.ok("get_planner_context", session=x.sid, kind=kind, **kw)


def propose(x: Ctx, **kw: Any) -> dict[str, Any]:
    return x.c.ok("propose_intent", session=x.sid, **kw)


def limit_entry(doc: str, **over: Any) -> dict[str, Any]:
    e: dict[str, Any] = {
        "id": "C1_DECAP",
        "rule": "PROX-DECAP",
        "param": "max_distance_mm",
        "value": 3,
        "on": {"part": "C1"},
        "citations": [{"doc": doc, "quote": QUOTE}],
    }
    e.update(over)
    return e


def intent_doc(x: Ctx) -> dict[str, Any]:
    return loads_intent(x.intent.read_text(encoding="utf-8"))


def approve_in_file(x: Ctx, ref_id: str) -> None:
    """What `copperlint intent approve` does, by hand: a person's edit of the intent file."""
    doc = intent_doc(x)
    for e in doc["limits"]:
        if e["id"] == ref_id:
            e["status"] = "approved"
            e["provenance"].update(approved_by="Jane Doe", approved_at="2026-12-08T11:00:00Z")
    x.intent.write_text(dumps_intent(doc), encoding="utf-8")


def adc_board() -> str:
    """A synthetic board: an ADC, a reference IC with its capacitor, two ground nets bridged by a ferrite."""
    cap = "Capacitor_SMD:C_0603"
    return synthetic_board(
        synthetic_part("U1", 10, 10, ADC_PADS, value="ADS1115"),
        synthetic_part(
            "U2",
            30,
            10,
            [("1", "", "+5V"), ("2", "", "/VREF"), ("3", "", "GNDA"), ("4", "", "GNDA")],
            value="REF5025",
        ),
        synthetic_part("C1", 14, 20, [("1", "", "/VREF"), ("2", "", "GNDA")], value="10u", lib=cap),
        synthetic_part("C2", 18, 20, [("1", "", "+5V"), ("2", "", "GNDD")], value="100n", lib=cap),
        synthetic_part("C7", 40, 5, [("1", "", "+5V"), ("2", "", "GNDA")], value="1u", lib=cap),
        synthetic_part("C8", 44, 5, [("1", "", "+5V"), ("2", "", "GNDD")], value="1u", lib=cap),
        synthetic_part(
            "FB1", 40, 30, [("1", "", "GNDA"), ("2", "", "GNDD")], value="Ferrite", lib="Inductor_SMD:L_0603"
        ),
    )


# ---- the tool list ------------------------------------------------------------------------------------


def test_two_tools_added_and_no_approval_tool() -> None:
    names = [t["name"] for t in schemas.tool_list()]
    assert len(names) == 28
    assert names[-5:-3] == ["get_planner_context", "propose_intent"]
    assert not any("approve" in n or "fetch" in n for n in names)
    by = {t["name"]: t for t in schemas.tool_list()}
    assert by["get_planner_context"]["annotations"]["readOnlyHint"] is True
    assert by["propose_intent"]["annotations"]["readOnlyHint"] is False


def test_tool_list_size_stays_small() -> None:
    size = len(json.dumps(schemas.tool_list(), sort_keys=True, indent=2, ensure_ascii=False))
    assert size < 55000, size
    added = [t for t in schemas.tool_list() if t["name"] in ("get_planner_context", "propose_intent")]
    assert len(json.dumps(added, sort_keys=True, indent=2)) < 5500


# ---- parts, fetching ----------------------------------------------------------------------------------


def test_parts_missing_then_registered_and_fetch_policy(ctx: Ctx, tmp_path: Path) -> None:
    out = get(ctx, "parts")
    rows = {r["mpn"]: r for r in out["items"] if r["mpn"]}
    assert rows["RJ45-X1"]["status"] == "missing" and rows["RJ45-X1"]["refs"] == ["J4"]
    assert out["fetch"]["allowed"] is False and "documents.fetch" in out["fetch"]["reason"]
    doc = add_html(ctx, tmp_path)
    again = get(ctx, "parts", refs=["J4"])
    assert [r["status"] for r in again["items"]] == ["have"] and again["items"][0]["docs"] == [doc]


def test_fetch_is_refused_with_the_reason_and_makes_no_request(
    ctx: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise AssertionError("a network request was made")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", boom)
    err = ctx.c.err("get_planner_context", "documents_not_allowed", session=ctx.sid, kind="fetch")
    assert "documents.fetch" in err["message"] and "documents add" in err["message"]


# ---- documents ----------------------------------------------------------------------------------------


def test_document_find_and_pages_html(ctx: Ctx, tmp_path: Path) -> None:
    doc = add_html(ctx, tmp_path)
    found = get(ctx, "document", doc=doc, find="LOADING capacitor")
    assert [m["page"] for m in found["items"]] == [1] and "22 pF" in found["items"][0]["snippet"]
    pages = get(ctx, "document", doc=doc)
    assert QUOTE in "".join(u["text"] for u in pages["items"]).replace("\n", " ")
    assert pages["doc"]["pages"] == 1
    err = ctx.c.err(
        "get_planner_context", "unknown_document", session=ctx.sid, kind="document", doc="sha256:" + "0" * 64
    )
    assert "not in the document store" in err["message"]
    ctx.c.err("get_planner_context", "invalid_arguments", session=ctx.sid, kind="document")


@pytest.mark.skipif(not pdf_support_installed(), reason="pypdf not installed")
def test_document_pdf_pages_cursor_and_page_check(ctx: Ctx, tmp_path: Path) -> None:
    f = tmp_path / "ds.pdf"
    long_page = ["word " * 20 for _ in range(60)]  # ~6000 characters on one page
    f.write_bytes(make_pdf([*SAMPLE_PAGES, long_page]))
    doc = ctx.store.register_file(f, mpn="RJ45-X1").doc
    first = get(ctx, "document", doc=doc, pages={"from": 1, "to": 4})
    assert first["doc"]["pages"] == 4 and first["page"]["next_cursor"]
    texts = list(first["items"])
    cur = first["page"]["next_cursor"]
    again = get(ctx, "document", doc=doc, pages={"from": 1, "to": 4})
    assert again == first  # same arguments, same bytes
    while cur:
        nxt = get(ctx, "document", cursor=cur, doc=doc, pages={"from": 1, "to": 4})
        texts += nxt["items"]
        cur = nxt["page"]["next_cursor"]
    assert [t["page"] for t in texts] == sorted(t["page"] for t in texts)
    assert max(t["page"] for t in texts) == 4
    assert any("part" in t for t in texts if t["page"] == 4)  # the long page is split
    # a quote that is on page 2 cited as page 1 is refused with the page it is on
    quote = next(line for line in SAMPLE_PAGES[1] if "within" in line)
    out = propose(
        ctx,
        entries=[
            {
                "section": "limits",
                "entry": limit_entry(doc, value=2, citations=[{"doc": doc, "page": 1, "quote": quote}]),
            }
        ],
    )
    row = out["results"][0]
    assert (
        row["state"] == "refused"
        and "found_other_page" in row["reasons"][0]
        and "page 2" in row["reasons"][0]
    )
    assert not out["written"] and not ctx.intent.exists()


def test_kinds_unknowns_and_verify_of_an_empty_intent(ctx: Ctx) -> None:
    everything = get(ctx, "kinds")
    assert everything["page"]["next_cursor"] and everything["page"]["total"] > everything["page"]["returned"]
    kinds = get(ctx, "kinds", refs=["PROX-DECAP"])
    decap = next(r for r in kinds["items"] if r["param"] == "max_distance_mm")
    assert decap["stricter"] == "lower" and "part" in decap["on"] and decap["unit"] == "mm"
    only = get(ctx, "kinds", refs=["CON-DIST"])
    assert [r["rule"] for r in only["items"]] == ["CON-DIST"]
    dist = only["items"][0]
    assert dist["section"] == "constraints" and "max_mm" in dist["fields"]
    unknowns = get(ctx, "unknowns")
    assert unknowns["items"] and {r["type"] for r in unknowns["items"]} <= {"unknown", "inactive_rule"}
    assert not any(str(r.get("rule", "")).startswith("CON-") for r in unknowns["items"])
    assert get(ctx, "verify")["items"] == []


# ---- proposing ----------------------------------------------------------------------------------------


def test_proposing_inside_an_open_transaction_is_refused_until_it_closes(ctx: Ctx, tmp_path: Path) -> None:
    doc = add_html(ctx, tmp_path)
    ctx.c.ok("begin", session=ctx.sid, label="t")
    ctx.c.err(
        "propose_intent",
        "transaction_open",
        session=ctx.sid,
        entries=[{"section": "limits", "entry": limit_entry(doc)}],
    )
    assert not ctx.intent.exists() or "C1_DECAP" not in ctx.intent.read_text(encoding="utf-8")
    dry = propose(ctx, entries=[{"section": "limits", "entry": limit_entry(doc)}], dry_run=True)
    assert dry["written"] is False
    ctx.c.ok("rollback", session=ctx.sid)
    assert propose(ctx, entries=[{"section": "limits", "entry": limit_entry(doc)}])["written"] is True


def test_cited_limit_round_trip_proposed_only(ctx: Ctx, tmp_path: Path) -> None:
    doc = add_html(ctx, tmp_path)
    board_bytes = ctx.board.read_bytes()
    out = propose(ctx, entries=[{"section": "limits", "entry": limit_entry(doc)}])
    row = out["results"][0]
    assert row["state"] == "proposed" and row["ref"] == "limits/C1_DECAP"
    assert row["checks"][0]["status"] == "found" and row["checks"][0]["value"] == "match"
    assert out["written"] is True and Path(out["intent_path"]) == ctx.intent
    saved = intent_doc(ctx)["limits"][0]
    assert saved["status"] == "proposed" and saved["provenance"]["by"] == "ai"
    assert "approved_by" not in saved["provenance"] and saved["bound"]["parts"]
    assert ctx.board.read_bytes() == board_bytes  # never the board
    assert not ctx.intent.with_suffix(".approvals.jsonl").exists()  # the approval log is not touched
    verified = get(ctx, "verify")
    assert verified["intent_hash"] == out["intent_hash_after"]
    assert verified["items"][0]["ok"] is True and verified["items"][0]["entry"] == "limits/C1_DECAP"
    # the proposal now lists as an entry; sending it again changes nothing
    again = propose(ctx, entries=[{"section": "limits", "entry": limit_entry(doc)}])
    assert again["results"][0]["state"] == "unchanged" and again["written"] is False
    assert again["intent_hash_after"] == out["intent_hash_after"]


def test_replacing_a_proposed_entry_and_withdrawing_it(ctx: Ctx, tmp_path: Path) -> None:
    doc = add_html(ctx, tmp_path)
    propose(ctx, entries=[{"section": "limits", "entry": limit_entry(doc)}])
    quote2 = "Keep the 22 pF loading capacitor within 3 mm of the crystal pin."
    out = propose(
        ctx,
        entries=[
            {
                "section": "limits",
                "entry": limit_entry(doc, value=3.0, note="again", citations=[{"doc": doc, "quote": quote2}]),
            }
        ],
    )
    assert out["results"][0]["state"] == "proposed" and out["results"][0]["replaced"] is True
    assert intent_doc(ctx)["limits"][0]["note"] == "again"
    gone = propose(ctx, withdraw=["limits/C1_DECAP", "limits/NOPE"])
    assert [r["state"] for r in gone["results"]] == ["withdrawn", "refused"]
    assert "limits" not in intent_doc(ctx)


def test_refusals_without_a_valid_citation(ctx: Ctx, tmp_path: Path) -> None:
    doc = add_html(ctx, tmp_path)
    cases = {
        "citation_missing": limit_entry(doc, citations=[]),
        "not_found": limit_entry(doc, citations=[{"doc": doc, "quote": QUOTE.replace("3 mm", "4 mm")}]),
        "unknown_document": limit_entry(doc, citations=[{"doc": "sha256:" + "1" * 64, "quote": QUOTE}]),
        "too_short": limit_entry(doc, citations=[{"doc": doc, "quote": "within 3 mm"}]),
    }
    for code, entry in cases.items():
        entry.pop("citations") if code == "citation_missing" else None
        out = propose(ctx, entries=[{"section": "limits", "entry": entry}])
        row = out["results"][0]
        assert row["state"] == "refused", code
        assert (
            code in row["reasons"][0]
            or (code == "unknown_document" and "doc_missing" in row["reasons"][0])
            or code == "too_short"
        ), row
        assert out["written"] is False
    assert not ctx.intent.exists()
    # a constraint needs one too
    con = {"kind": "CON-SIDE", "purpose": "keep C1 on top", "components": ["C1"], "side": "top"}
    out = propose(ctx, entries=[{"section": "constraints", "entry": con}])
    assert out["results"][0]["state"] == "refused" and "citation_missing" in out["results"][0]["reasons"][0]
    # an entry that is not a citation problem still fails on its own, the valid one beside it is written
    bad_part = limit_entry(doc, id="X", on={"part": "NOSUCH9"})
    good = limit_entry(doc)
    out = propose(
        ctx, entries=[{"section": "limits", "entry": bad_part}, {"section": "limits", "entry": good}]
    )
    assert [r["state"] for r in out["results"]] == ["refused", "proposed"] and out["written"] is True
    assert [e["id"] for e in intent_doc(ctx)["limits"]] == ["C1_DECAP"]


def test_a_reference_text_citation_is_proposed_but_not_a_document_check(ctx: Ctx) -> None:
    entry = limit_entry(
        "x", citations=[{"ref_text": "Vendor application note 12, section 3", "quote": QUOTE}]
    )
    out = propose(ctx, entries=[{"section": "limits", "entry": entry}])
    row = out["results"][0]
    assert row["state"] == "proposed" and row["checks"][0]["status"] == "no_document"


def test_approved_entries_are_never_touched(ctx: Ctx, tmp_path: Path) -> None:
    doc = add_html(ctx, tmp_path)
    propose(ctx, entries=[{"section": "limits", "entry": limit_entry(doc)}])
    approve_in_file(ctx, "C1_DECAP")
    before = ctx.intent.read_bytes()
    h = intent_doc(ctx)
    attempts: list[dict[str, Any]] = [
        {"entries": [{"section": "limits", "entry": limit_entry(doc, value=1)}]},  # same id, new value
        {"withdraw": ["limits/C1_DECAP"]},
        {"entries": [{"section": "limits", "entry": limit_entry(doc, id="NEW", status="approved")}]},
        {
            "entries": [
                {
                    "section": "limits",
                    "entry": limit_entry(doc, id="NEW2", provenance={"by": "ai", "approved_by": "Jane Doe"}),
                }
            ]
        },
    ]
    for kw in attempts:
        err = ctx.c.err("propose_intent", "intent_refused", session=ctx.sid, **kw)
        assert err["details"]["reasons"], kw
        assert ctx.intent.read_bytes() == before
    assert h["limits"][0]["status"] == "approved"
    # a different id for the same instance is a duplicate to look at, never a replacement
    out = propose(ctx, entries=[{"section": "limits", "entry": limit_entry(doc, id="OTHER", value=2)}])
    row = out["results"][0]
    assert row["state"] == "duplicate" and row["same_as"] == "limits/C1_DECAP" and out["written"] is False
    assert ctx.intent.read_bytes() == before


def test_stale_intent_hash_and_dry_run(ctx: Ctx, tmp_path: Path) -> None:
    doc = add_html(ctx, tmp_path)
    first = get(ctx, "verify")["intent_hash"]
    entries = [{"section": "limits", "entry": limit_entry(doc)}]
    dry = propose(ctx, entries=entries, dry_run=True, expected_intent_hash=first)
    assert dry["written"] is False and not ctx.intent.exists()
    real = propose(ctx, entries=entries, expected_intent_hash=first)
    assert real["written"] is True
    assert {k: v for k, v in real.items() if k != "written"} == {
        k: v for k, v in dry.items() if k != "written"
    } | {"state_hash": real["state_hash"]} or real["results"] == dry["results"]
    assert real["intent_hash_after"] == dry["intent_hash_after"]
    err = ctx.c.err(
        "propose_intent", "stale_intent", session=ctx.sid, entries=entries, expected_intent_hash=first
    )
    assert err["details"]["intent_hash"] == real["intent_hash_after"]


def test_invalid_arguments(ctx: Ctx) -> None:
    ctx.c.err("propose_intent", "invalid_arguments", session=ctx.sid)
    ctx.c.err(
        "propose_intent", "invalid_arguments", session=ctx.sid, entries=[{"section": "board", "entry": {}}]
    )
    too_many = [{"section": "limits", "entry": {"id": f"E{i}"}} for i in range(15)]
    ctx.c.err("propose_intent", "invalid_arguments", session=ctx.sid, entries=too_many, withdraw=["a/b"] * 6)
    ctx.c.err("get_planner_context", "invalid_arguments", session=ctx.sid, kind="nope")
    ctx.c.err(
        "get_planner_context", "invalid_arguments", session=ctx.sid, kind="suggestions", sections=["nope"]
    )


# ---- suggestions --------------------------------------------------------------------------------------


def test_suggestions_accept_and_the_rest_stay(ctx: Ctx) -> None:
    out = get(ctx, "suggestions")
    rows = out["items"]
    assert rows and all(r["change"] == "new" for r in rows)
    anchors = [r["ref"] for r in rows if r["section"] == "anchors"]
    assert anchors
    only = get(ctx, "suggestions", sections=["anchors"])
    assert {r["section"] for r in only["items"]} == {"anchors"}
    full = get(ctx, "suggestions", refs=[anchors[0]])
    entry = full["items"][0]["entry"]
    assert entry["status"] == "proposed" and entry["provenance"]["by"] == "auto"
    board_bytes = ctx.board.read_bytes()
    res = propose(ctx, accept=anchors[:2])
    assert [r["state"] for r in res["results"]] == ["proposed", "proposed"] and res["written"] is True
    doc = intent_doc(ctx)
    assert {e["id"] for e in doc["anchors"]} == {a.split("/")[1] for a in anchors[:2]}
    assert all(e["status"] == "proposed" for e in doc["anchors"]) and doc["components"]
    left = {r["ref"] for r in get(ctx, "suggestions", sections=["anchors"])["items"]}
    assert not left & set(anchors[:2])
    bad = propose(ctx, accept=["anchors/NOT_A_SUGGESTION"])
    assert bad["results"][0]["state"] == "refused" and bad["written"] is False
    assert ctx.board.read_bytes() == board_bytes


def test_suggestions_include_the_mixed_signal_and_front_end_sections(tmp_path: Path) -> None:
    for x in make_ctx(tmp_path, adc_board()):
        rows = get(x, "suggestions")["items"]
        sections = {r["section"] for r in rows}
        assert {"data_converters", "references", "ground_domains"} <= sections, sections
        conv = next(r["ref"] for r in rows if r["section"] == "data_converters")
        res = propose(x, accept=[conv])
        assert res["results"][0]["state"] == "proposed" and res["written"] is True
        saved = intent_doc(x)["data_converters"][0]
        assert saved["status"] == "proposed" and saved["provenance"]["by"] == "auto"
        assert "U1" in {v["ref"] for v in intent_doc(x)["components"].values()}


# ---- determinism --------------------------------------------------------------------------------------


def test_reads_and_dry_runs_are_byte_identical(ctx: Ctx, tmp_path: Path) -> None:
    doc = add_html(ctx, tmp_path)

    def snap() -> list[str]:
        outs = [get(ctx, k) for k in ("parts", "suggestions", "unknowns", "kinds", "verify")]
        outs.append(get(ctx, "document", doc=doc))
        outs.append(propose(ctx, entries=[{"section": "limits", "entry": limit_entry(doc)}], dry_run=True))
        return [json.dumps(o, sort_keys=True) for o in outs]

    assert snap() == snap()


def test_the_intent_file_is_the_same_bytes_for_the_same_proposal(tmp_path: Path, fixed_clock: None) -> None:
    # the entry's provenance carries the proposal time to the second: the two runs compare equal only on a
    # frozen clock, so the test names the fixture (autouse here) to hold also when it is called on its own
    def run(sub: str) -> bytes:
        base = tmp_path / sub
        base.mkdir()
        text = committed_boards()["n0183to2k"].read_text(encoding="utf-8")
        for x in make_ctx(base, text):
            f = base / "ds.html"
            f.write_bytes(HTML)
            doc = x.store.register_file(f, mpn="RJ45-X1").doc
            propose(x, entries=[{"section": "limits", "entry": limit_entry(doc)}])
            return x.intent.read_bytes()
        raise AssertionError

    assert run("a") == run("b")
    assert yaml.safe_load(run("c"))["limits"][0]["id"] == "C1_DECAP"


FRESH_INTENT = "schema: copperlint/intent@0\nproject: {name: t, found_placement: ignore}\n"


def test_the_planner_context_says_the_current_positions_carry_no_intent_while_the_switch_is_on(
    tmp_path: Path,
) -> None:
    text = committed_boards()["n0183to2k"].read_text(encoding="utf-8")
    for name, intent in (("a", None), ("b", FRESH_INTENT)):
        (tmp_path / name).mkdir()
        gen = make_ctx(tmp_path / name, text, intent)
        x = next(gen)
        try:
            out = get(x, "kinds")
            flow = x.c.ok("get_flow", session=x.sid)
            if intent is None:
                assert "found_placement" not in out and "found_placement" not in flow
            else:
                assert out["found_placement"]["mode"] == "ignore"
                assert "no intent" in out["found_placement"]["note"]
                assert flow["found_placement"] == "ignore"
                place = next(s for s in flow["stages"] if s["id"] == "place")
                assert place["status"] == "todo" and place["summary"].startswith("Starting fresh")
        finally:
            gen.close()


def test_an_agent_cannot_turn_the_switch_off_or_on() -> None:
    from copperlint.intent.approval import ApprovalError, apply_agent_change

    old = {"schema": "copperlint/intent@0", "project": {"name": "t", "found_placement": "ignore"}}
    off = {"schema": "copperlint/intent@0", "project": {"name": "t"}}
    on = {"schema": "copperlint/intent@0", "project": {"name": "t", "found_placement": "ignore"}}
    with pytest.raises(ApprovalError):
        apply_agent_change(old, off)
    with pytest.raises(ApprovalError):
        apply_agent_change(off, on)
    assert apply_agent_change(old, old) == old
