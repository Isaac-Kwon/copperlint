"""Boards and helpers for the staged-assembly solver tests."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from hard_boards import MM, rect
from place_boards import synth

from copperlint.core.model import BoardStatic, Outline, Placement, Routing
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import board_facts_provider, default_ruleset, load_fab, load_intent

ROOT = Path(__file__).resolve().parents[3]
Board = tuple[BoardStatic, Placement, Routing, Mapping[str, Any]]


def fixture_board(name: str) -> Board:
    """``<dir>/<file>`` under fixtures/boards: static, placement, routing, facts."""
    text = (ROOT / "fixtures" / "boards" / f"{name}.kicad_pcb").read_text(encoding="utf-8")
    read = parse_board(text)
    facts = board_facts_provider(text, read)(read.static, read.placement, read.routing, load_intent(None))
    return read.static, read.placement, read.routing, facts


def with_outline(pl: Placement, w: int, h: int) -> Placement:
    return replace(pl, outline=Outline(rect(0, 0, w, h)))


def ic_cluster(n_caps: int = 6, seed: int = 3) -> tuple[Board, tuple[int, ...], int]:
    """A synthetic board on a 50 x 50 mm outline and the rows of one IC, ``n_caps`` of its decoupling caps
    and a crystal (a resistor with two other capacitors as load caps). Returns the board, the rows, the IC."""
    static, pl, rt, facts = synth(40, seed)
    pl = with_outline(pl, 50 * MM, 50 * MM)
    ic = 0
    key = static.footprints[ic].key
    caps = [
        static.index[str(d["component"]["id"])]
        for d in facts["decap_candidates"]
        if d["class"] == "decap" and any(p["id"] == key for p in d["pins"])
    ]
    caps = sorted(set(caps))[:n_caps]
    free = [i for i, fp in enumerate(static.footprints) if fp.ref.startswith("C") and i not in caps]
    xt = next(i for i, fp in enumerate(static.footprints) if fp.ref.startswith("R"))
    loads = free[:2]
    facts = dict(facts)
    facts["crystals"] = [
        {
            "component": {"id": static.footprints[xt].key, "ref": static.footprints[xt].ref},
            "load_caps": [{"id": static.footprints[c].key, "ref": static.footprints[c].ref} for c in loads],
        }
    ]
    rows = tuple(sorted({ic, *caps, xt, *loads}))
    return (static, pl, rt, facts), rows, ic


FAB = load_fab(None)
RULESET = default_ruleset()
