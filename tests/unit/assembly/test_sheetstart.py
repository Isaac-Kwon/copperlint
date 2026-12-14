"""``start: sheets``: one group per schematic sheet instance with parts."""

from __future__ import annotations

import dataclasses
from typing import Any

from copperlint.intent.assembly import author, sheetstart
from copperlint.intent.assembly.params import DEFAULT

from .boards import build, cap, hole, ic, res


def _board() -> tuple[Any, Any, Any]:
    parts = []
    for i, sheet in enumerate(("A", "A/B", "R1/X", "R2/X"), start=1):
        name = {"Sheetname": f"/{sheet}/"}
        chip = ic(f"U{i}", [f"V{i}"], sheet=sheet)
        c = cap(f"C{i}", f"V{i}", sheet=sheet)
        parts += [dataclasses.replace(p, fields=tuple(sorted({**dict(p.fields), **name}.items())))
                  for p in (chip, c)]  # fmt: skip
    root = dataclasses.replace(res("R9", "V1", "GND"), symbol_path="/pR9", fields=(("Sheetname", "/"),))
    return build([*parts, root, dataclasses.replace(hole("H1"), symbol_path=None)])


def _author(static: Any, facts: Any, intent: Any) -> Any:
    return author.author(
        sheetstart.sheet_spec(static), static, facts, intent, DEFAULT, board_file="b.kicad_pcb",
        actor="human:ui", origin="proposer",
    )  # fmt: skip


def test_one_group_per_sheet_instance_nested_below_the_root() -> None:
    static, facts, intent = _board()
    out = _author(static, facts, intent)
    by = {c["id"]: c for c in out.doc["clusters"]}
    sheets = {"sh-A", "sh-A.B", "sh-R1.X", "sh-R2.X", "sh-root"}
    assert sheets <= set(by)
    assert by["sh-A.B"]["parent"] == "sh-A"
    assert all(by[g]["parent"] is None for g in sheets - {"sh-A.B"})
    assert all(by[g]["origin"] == "proposer" for g in sheets)
    assert out.unassigned == ["H1"]


def test_no_fill_leaf_crosses_a_sheet_group_and_ids_are_stable() -> None:
    static, facts, intent = _board()
    out = _author(static, facts, intent)
    by = {c["id"]: c for c in out.doc["clusters"]}
    for c in out.doc["clusters"]:
        if c["origin"] == "fill":
            parent = by[c["parent"]]
            assert parent["origin"] == "proposer"
            number = {m["ref"][1:] for m in c["members"]}
            assert len(number) == 1, c
    parents = {c["parent"] for c in out.doc["clusters"]}
    assert all(c["seed"] for c in out.doc["clusters"] if c["id"] not in parents)
    assert [c["id"] for c in _author(static, facts, intent).doc["clusters"]] == list(by)


def test_block_takes_no_seed() -> None:
    static, facts, intent = _board()
    spec = {"groups": [{"id": "g", "block": True, "seed": "U1", "members": ["U1"]}]}
    try:
        author.author(spec, static, facts, intent, DEFAULT, board_file="b", actor="a")
    except author.SpecError as exc:
        assert any(e["path"].endswith(".block") for e in exc.errors)
    else:
        raise AssertionError("block with a seed must be refused")
