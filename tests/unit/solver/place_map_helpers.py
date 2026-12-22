"""Fixture loading for the placement-map tests (and the one-off golden script)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from copperlint.core.model import (
    BoardStatic,
    Placement,
    Routing,
    fab_hash,
    intent_hash,
    routing_hash,
    state_hash,
    static_hash,
)
from copperlint.io.component_loader import ComponentKnowledge
from copperlint.pipeline import (
    NO_FAB,
    RULESET_VERSION,
    _load_text_and_board,
    board_facts_provider,
    default_ruleset,
    load_intent,
)
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.place.geom import outline_box
from copperlint.solver.place_map import BBox, MapRequest, PlacementMap, map_evaluator, placement_map

ROOT = Path(__file__).resolve().parents[3]
BOARDS = ROOT / "fixtures" / "boards"
GOLDEN = ROOT / "tests" / "golden" / "place_map"
UNROUTED = "hasp-switchplate"
ROUTED = "i2c-moisture-sensor"
REQUEST = {"pitch_nm": 500_000, "radius_nm": 4_000_000, "exact_cells": 4}


@dataclass
class Model:
    name: str
    static: BoardStatic
    placement: Placement
    routing: Routing
    facts: Any
    intent: Any

    def evaluator(self) -> Evaluator:
        return map_evaluator(
            self.static, self.placement, self.routing, self.intent, NO_FAB, default_ruleset(), self.facts
        )

    def state_hash(self) -> str:
        return state_hash(
            static_hash(self.static),
            self.placement,
            intent_hash(self.intent),
            fab_hash(NO_FAB),
            RULESET_VERSION,
            routing_hash(self.routing),
        )

    def box(self) -> BBox:
        x0, y0, x1, y1 = outline_box(self.placement.outline)
        ox, oy = self.static.origin
        return (x0 + ox, y0 + oy, x1 + ox, y1 + oy)

    def map(self, ev: Evaluator | None = None, **req: Any) -> PlacementMap:
        kw: dict[str, Any] = {"row": 0, **REQUEST, **req}
        return placement_map(
            ev or self.evaluator(),
            MapRequest(**kw),
            state_hash=self.state_hash(),
            outline_box=self.box(),
            locked=False,
        )


def load_model(name: str, *, routed: bool) -> Model:
    path = next((BOARDS / name).glob("*.kicad_pcb"))
    text, read = _load_text_and_board(path)
    routing = read.routing if routed else Routing()
    intent = load_intent(None)
    provider = board_facts_provider(text, read, ComponentKnowledge(read_heights=False))
    facts = provider(read.static, read.placement, routing, intent)
    return Model(name, read.static, read.placement, routing, facts, intent)


def golden_cases() -> dict[str, Model]:
    return {UNROUTED: load_model(UNROUTED, routed=False), ROUTED: load_model(ROUTED, routed=True)}
