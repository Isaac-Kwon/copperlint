"""``get_assembly kind: tree``: the builder, its paging and its import boundary."""

from __future__ import annotations

import ast
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from copperlint.daemon.assembly import AssemblyService
from copperlint.intent.assembly import model, sheetstart, tree
from copperlint.mcp.paging import size

from .boards import build, cap, hole, ic


def _board(extra: int = 0) -> tuple[Any, Any, Any]:
    parts = [
        ic("U1", ["V1"], sheet="A"),
        cap("C2", "V1", sheet="A"),
        cap("C10", "V1", sheet="A"),
        cap("C3", "V2", sheet="B"),
        dataclasses.replace(hole("H1"), symbol_path=None),
    ]
    parts += [cap(f"C{100 + i}", "V1", sheet="B") for i in range(extra)]
    return build(parts)


def _doc(static: Any) -> dict[str, Any]:
    key = {f.ref: f.key for f in static.footprints}
    leaf = {
        "id": "lf", "parent": "blk", "kind": "digital", "seed": {"id": key["U1"]},
        "members": [{"id": key[r]} for r in ("C10", "U1", "C2")],
    }  # fmt: skip
    doc = {
        "schema": model.SCHEMA,
        "board": {"file": "b.kicad_pcb"},
        "clusters": [{"id": "blk", "kind": "block", "members": []}, leaf],
        "unassigned_ok": [{"id": key["H1"], "reason": "mounting hole"}],
    }
    return model.normalize(doc, static)


def _build(doc: Any, static: Any, facts: Any, **kw: Any) -> Any:
    return tree.build_tree(doc, static, facts, held=frozenset(), locked=frozenset(), **kw)


def test_every_part_once_in_tree_order() -> None:
    static, facts, _ = _board()
    head, rows = _build(_doc(static), static, facts)
    assert [r.get("id") or r["ref"] for r in rows] == ["blk", "lf", "C2", "C10", "U1", "C3", "H1"]
    assert rows[0]["total"] == 3 and rows[0]["own"] == 0 and rows[1]["seed"] == "U1"
    assert rows[-1]["ok"] == "mounting hole" and rows[-1]["sheet"] is None and rows[-1]["in"] is None
    assert head["counts"] == {
        "clusters": 2, "parts": 5, "grouped": 3, "loose": 1, "accepted": 1, "board_only": 1,
    }  # fmt: skip
    assert json.dumps(_build(_doc(static), static, facts)) == json.dumps((head, rows))


def test_without_a_plan_every_part_is_in_the_pool() -> None:
    static, facts, _ = _board()
    head, rows = _build(None, static, facts, ids=False, compact=True)
    assert head["plan_hash"] is None and head["check"] is None
    assert sorted(r["ref"] for r in rows) == sorted(f.ref for f in static.footprints)
    assert all("sid" in r and "key" not in r and "fp" not in r for r in rows)
    assert [s["sheet"] for s in head["sheets"]] == ["sA", "sB"]


def test_check_codes_names_and_counts() -> None:
    row = {"id": "g", "flags": ["wide", "parts>8", "own>4", "lone"], "apart": ["a", "b", "+3"]}
    assert tree.check_codes({"groups": [row, {"id": "h"}]}) == {
        "g": {
            "codes": ["wide_root", "big_leaf", "big_block", "lone", "apart:5"],
            "items": {"apart": ["a", "b"]},
        }
    }


def test_pages_fit_the_budget_and_only_holds_expire_the_cursor(tmp_path: Path) -> None:
    static, facts, intent = _board(extra=1000)
    snap = SimpleNamespace(
        static=static,
        facts=facts,
        intent=intent,
        placement=SimpleNamespace(n=len(static.footprints), locked=[False] * len(static.footprints)),
        frozen=frozenset(),
        state_hash="sha256:" + "0" * 64,
    )
    session = SimpleNamespace(
        assembly_snapshot=lambda: snap, assembly_plan_path=lambda: str(tmp_path / "assembly.yaml")
    )
    service = AssemblyService(session)  # type: ignore[arg-type]

    def page(cursor: str | None) -> dict[str, Any]:
        return service.get("tree", None, cursor, "agent:t", compact=True)

    first = page(None)
    seen, out = 0, first
    while True:
        assert size(out) <= 6000
        seen += len(out["rows"])
        if out["page"]["next_cursor"] is None:
            break
        out = page(out["page"]["next_cursor"])
    assert seen == len(static.footprints)
    cursor = first["page"]["next_cursor"]
    snap.state_hash = "sha256:" + "1" * 64  # a move
    assert page(cursor)["rows"]
    snap.frozen = frozenset({0})
    try:
        page(cursor)
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", "") == "cursor_expired"
    else:
        raise AssertionError("a hold change must expire the cursor")


def test_the_builders_import_no_daemon_bridge_or_mcp() -> None:
    for module in (tree, sheetstart):
        source = Path(str(module.__file__)).read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom):
                assert not str(node.module).startswith(
                    ("copperlint.daemon", "copperlint.bridge", "copperlint.mcp")
                )
