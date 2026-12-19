"""Builders of valid variants documents for the tests."""

from __future__ import annotations

import copy
from typing import Any

from copperlint.solver.variants.ids import moves_hash, set_id, variant_id

BASE: dict[str, Any] = {
    "state_hash": "sha256:" + "a" * 64,
    "plan_hash": None,
    "intent_hash": "sha256:" + "b" * 64,
    "fab_hash": "sha256:" + "c" * 64,
    "kernel_version": "0.2.0",
}
REQUEST: dict[str, Any] = {
    "n": 2,
    "strategies": ["seed", "rotations"],
    "route_top_k": 1,
    "seed": 7,
    "mode": None,
}
SCOPE: dict[str, Any] = {"board": True}


def score(hard: int = 0, soft: float = 1.5) -> dict[str, Any]:
    return {"hard": hard, "hard_mag": float(hard), "soft": soft, "by_rule": {"PLACE-SPREAD": [1, 0.0, soft]}}


def metrics(open_: int = 3, route: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "moved": 2,
        "spread_ratio": 0.8,
        "hpwl_mm": 120.5,
        "rudy_peak": None,
        "rudy_overflow_tiles": None,
        "coarse": {"open": open_, "connections": 40},
        "route": route,
    }


def moves(shift: int = 0) -> list[dict[str, Any]]:
    return [
        {"id": "kicad:U1", "x_mm": 10.0 + shift, "y_mm": 20.0, "rot_deg": 90.0},
        {"id": "kicad:C1", "x_mm": 12.5, "y_mm": 20.25, "rot_deg": 0.0},
    ]


def variant(strategy: str = "seed", seed: int = 11, shift: int = 0) -> dict[str, Any]:
    strat = {"kind": strategy, "params": {"round": 0}}
    return {
        "schema": "copperlint/variants@0",
        "kind": "variant",
        "set": set_id(BASE, SCOPE, REQUEST),
        "id": variant_id(BASE, SCOPE, strat, seed),
        "base": copy.deepcopy(BASE),
        "strategy": strat,
        "seed": seed,
        "status": "ready",
        "deterministic": True,
        "moves": moves(shift),
        "score": score(),
        "metrics": metrics(),
    }


def index(n: int = 2) -> dict[str, Any]:
    rows = []
    for i in range(n):
        v = variant("seed", 11 + i, shift=i)
        rows.append(
            {
                "id": v["id"],
                "rank": i + 1,
                "label": f"A{i + 1}",
                "strategy": "seed",
                "seed": v["seed"],
                "status": "ready",
                "moves_hash": moves_hash(v["moves"]),
                "score": score(0, 1.5 + i),
                "metrics": metrics(3 + i),
                "rank_basis": "coarse",
            }
        )
    return {
        "schema": "copperlint/variants@0",
        "kind": "index",
        "set": set_id(BASE, SCOPE, REQUEST),
        "scope": copy.deepcopy(SCOPE),
        "base": copy.deepcopy(BASE),
        "request": copy.deepcopy(REQUEST),
        "variants": rows,
        "dropped": [],
        "picked": None,
    }
