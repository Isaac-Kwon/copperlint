"""The three routing-stage rules on the committed boards: no crash, deterministic, sane counts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic
from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.engine import lint_body
from copperlint.rules.registry import REGISTRY, Registry, RuleSet, load_catalog

ROOT = Path(__file__).resolve().parents[4]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))
IDS = ("ESD-FIRST", "LOOP-AREA", "PROX-DECAP-TOPO")


def loop_intent(static: BoardStatic) -> dict[str, Any]:
    """A hot loop from the first two-pad part and the first larger part that shares both of its nets."""
    for small in static.footprints:
        nets = [p.net for p in small.pads]
        if len(small.pads) != 2 or None in nets or nets[0] == nets[1]:
            continue
        for big in static.footprints:
            if len(big.pads) <= 2 or big is small:
                continue
            a = next((p for p in big.pads if p.net == nets[0]), None)
            b = next((p for p in big.pads if p.net == nets[1]), None)
            if a is not None and b is not None:
                pins = [f"{small.ref}.{small.pads[0].number}", f"{big.ref}.{a.number}"]
                pins += [f"{big.ref}.{b.number}", f"{small.ref}.{small.pads[1].number}"]
                return {
                    "hot_loops": [
                        {"id": "HL", "status": "approved", "provenance": {"by": "human"}, "pins": pins}
                    ]
                }
    return {}


def body(path: Path) -> str:
    result = load_board(path)
    reg = Registry()
    for rule_id in IDS:
        reg.register(REGISTRY.get(rule_id))
    ruleset = RuleSet.from_registry(reg, load_catalog(), "0.1.0")
    intent = loop_intent(result.static)
    facts = extract_facts(result.static, result.routing, intent, {})
    out = lint_body(result.static, result.placement, result.routing, intent, {}, ruleset, facts=facts)
    return json.dumps(out, sort_keys=True)


@pytest.mark.parametrize("path", BOARDS, ids=[p.parent.name for p in BOARDS])
def test_boards_lint_without_crash_and_deterministically(path: Path) -> None:
    first = body(path)
    assert first == body(path)
    doc = json.loads(first)
    rules = doc["ruleset"]["rules"]
    assert rules["LOOP-AREA"]["status"] == "ran"
    assert all(rules[i]["status"] in ("ran", "not_applicable") for i in IDS)
    by_rule = doc["summary"]["by_rule"]
    for rule_id, row in by_rule.items():
        assert 0 <= row["instances_fired"] <= row["instances_checked"], rule_id
    assert all(v["cost"] > 0 for v in doc["violations"])
