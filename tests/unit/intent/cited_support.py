"""A synthetic board, document store and ``limits`` entry for the evidence-based approval tests."""

from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from intent_support import SYM, board, doc, prov
from support.mkpdf import SAMPLE_PAGES, make_pdf

from copperlint.core.model import BoardStatic
from copperlint.intent import entries
from copperlint.intent.evidence import Stricter, bind_parts
from copperlint.io.documents import DocStore

MPN = "TPS62130RGTR"
QUOTE = "Place C1 within 2 mm of pin VIN."
U1, C1 = SYM[1], SYM[2]


def board_with_parts() -> BoardStatic:
    static, _ = board()
    fps = tuple(
        replace(f, fields=(("MPN", MPN), ("Value", "TPS62130")))
        if f.ref == "U1"
        else replace(f, fields=(("Value", "10uF"),))
        if f.ref == "C1"
        else f
        for f in static.footprints
    )
    return replace(static, footprints=fps)


def unit_info(rule: str, param: str) -> tuple[str | None, Stricter | None]:
    return ("mm", "lower")


def make_store(tmp_path: Path, pages: Any = SAMPLE_PAGES) -> tuple[DocStore, str]:
    f = tmp_path / "ds.pdf"
    f.write_bytes(make_pdf(pages))
    store = DocStore(tmp_path / "store", timeout_s=60)
    return store, store.register_file(f).doc


def limit_entry(static: BoardStatic, doc_id: str, **over: Any) -> dict[str, Any]:
    e: dict[str, Any] = {
        "id": "L1",
        "provenance": prov("ai", None),
        "status": "proposed",
        "rule": "PROX-DECAP",
        "param": "max_distance_mm",
        "value": 2.0,
        "on": {"part": U1},
        "citations": [{"doc": doc_id, "page": 2, "quote": QUOTE, "mpn": "TPS62130"}],
        "bound": bind_parts(static, [U1]),
    }
    e.update(over)
    return copy.deepcopy(e)


def intent_with(entry: dict[str, Any]) -> dict[str, Any]:
    d = doc()
    d["limits"] = [entry]
    return d


@pytest.fixture
def limits_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    """Until the ``limits`` section is part of the entry kinds, add it for the test."""
    if "limits" not in entries.LIST_KINDS:
        monkeypatch.setattr(entries, "LIST_KINDS", (*entries.LIST_KINDS, "limits"))
