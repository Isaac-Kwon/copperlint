"""Both proximity rules on the committed boards, with facts built by a small stand-in extractor."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

import copperlint.rules.builtin  # noqa: F401  (registers the built-in rules)
from copperlint.core.model import BoardStatic
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, Registry, RuleSet, load_catalog

ROOT = Path(__file__).resolve().parents[4]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))
GROUND = re.compile(r"GND|VSS", re.I)
POWER = re.compile(r"^\+|^V(CC|DD|BAT|BUS|IN)", re.I)


def stand_in_facts(static: BoardStatic) -> dict[str, Any]:
    def ref(i: int) -> dict[str, str]:
        return {"id": static.footprints[i].key, "ref": static.footprints[i].ref}

    nets = {
        n.name: ("ground" if GROUND.search(n.name) else "power" if POWER.search(n.name) else "signal")
        for n in static.nets
    }
    decaps: list[dict[str, Any]] = []
    crystals: list[dict[str, Any]] = []
    for i, fp in enumerate(static.footprints):
        netted = [p for p in fp.pads if p.net]
        if fp.ref.startswith("C") and len(netted) == 2:
            kinds = {p.net: nets[p.net or ""] for p in netted}
            sup = [n for n, k in kinds.items() if k == "power"]
            gnd = [n for n, k in kinds.items() if k == "ground"]
            if len(sup) == 1 and len(gnd) == 1:
                pins = [
                    {**ref(j), "pad": p.number}
                    for j, other in enumerate(static.footprints)
                    if other.ref.startswith("U")
                    for p in other.pads
                    if p.net == sup[0]
                ]
                decaps.append({"component": ref(i), "class": "decap", "nets": [sup[0], gnd[0]], "pins": pins})
        if fp.ref.startswith("Y") and 2 <= len(fp.pads) <= 4:
            xnets = {p.net for p in netted if p.net and nets[p.net] != "ground"}
            clock = [
                {**ref(j), "pad": p.number}
                for j, other in enumerate(static.footprints)
                if other.ref.startswith("U")
                for p in other.pads
                if p.net in xnets
            ]
            caps = [
                ref(j)
                for j, other in enumerate(static.footprints)
                if other.ref.startswith("C") and any(p.net in xnets for p in other.pads)
            ]
            crystals.append({"component": ref(i), "load_caps": caps, "clock_pins": clock})
    return {
        "schema": "copperlint/facts@0",
        "nets": [{"name": n, "kind": k} for n, k in sorted(nets.items())],
        "decap_candidates": decaps,
        "crystals": crystals,
    }


def body(path: Path) -> str:
    result = load_board(path)
    reg = Registry()
    for rule_id in ("PROX-CRIT", "PROX-DECAP"):
        reg.register(REGISTRY.get(rule_id))
    ruleset = RuleSet.from_registry(reg, load_catalog(), "0.1.0")
    facts = stand_in_facts(result.static)
    out = lint_body(result.static, result.placement, result.routing, {}, {}, ruleset, facts=facts)
    return json.dumps(out, sort_keys=True)


@pytest.mark.parametrize("path", BOARDS, ids=[p.parent.name for p in BOARDS])
def test_boards_lint_without_crash_and_deterministically(path: Path) -> None:
    first = body(path)
    assert first == body(path)
    doc = json.loads(first)
    assert doc["ruleset"]["rules"]["PROX-DECAP"]["status"] == "ran"
    assert doc["ruleset"]["rules"]["PROX-CRIT"]["status"] == "ran"
    assert all(v["cost"] > 0 for v in doc["violations"])
