"""Synthetic assembly cards for the assembler text and evaluation tests (no board data)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from copperlint.chat import asm_prompt as ap

JsonDict = dict[str, Any]

SUMMARY: JsonDict = {
    "counts": {"todo": 75, "staged": 1, "placed": 11, "skipped": 0},
    "loose": 23,
    "current": "st:cl-3f9a0c2d1e:1",
    "last": [{"step_id": "st:cl-0a1b2c3d4e:1", "answer": "accept", "result": "committed"}],
    "review": "none",
    "warnings": [],
}


def members(n: int, long: bool = False) -> list[list[str]]:
    rows = [["U4", "ADS8688" + ("X" * 40 if long else ""), "TSSOP-38"]]
    rows += [
        [f"C{40 + i}", ("100nF" if i % 2 else "10uF") + ("Y" * 40 if long else ""), "0402"]
        for i in range(n - 1)
    ]
    return rows[:8]


def stage_card(
    *, hard: int = 0, attempt: int = 1, parts: int = 9, kind: str = "converter", long: bool = False
) -> JsonDict:
    answers = ["accept", "retry", "split", "skip"]
    default = "accept" if hard == 0 else ("retry" if attempt < 3 else ("split" if parts >= 3 else "skip"))
    return {
        "step_id": "st:cl-3f9a0c2d1e:1",
        "n": 12,
        "of": 87,
        "phase": "stage",
        "status": "ready",
        "plan_hash": "ph1",
        "cluster": {
            "id": "cl-3f9a0c2d1e" if not long else "cl-" + "x" * 45,
            "label": "U4 ADS8688" + (" very long label" * 6 if long else ""),
            "kind": kind,
            "domain": "analog",
            "parent": "blk-analog-ch1",
            "parts": parts,
            "members": members(parts, long),
            "more": max(0, parts - 8),
            "ext_nets": ["REFIO", "SCLK", "SDO", "CS", "AIN0", "AIN1"],
            "slack_mm": 1.0,
        },
        "local": {"hard": hard, "soft": 0.42, "by_rule": {"PROX-DECAP": 0.30, "ORDER-A": 0.1, "ZZ": 0.02}},
        "answers": answers,
        "default": default,
        "attempt": attempt,
        "needs_person": False,
    }


def floor_card(*, n_cands: int = 5, attempt: int = 1, first_ok: int = 1, long: bool = False) -> JsonDict:
    cands: list[JsonDict] = []
    for i in range(n_cands):
        bad = i < first_ok
        cands.append(
            {
                "i": i,
                "at_mm": [182.4 + i, 20.0],
                "rot_deg": 90 * (i % 4),
                "d": {"hard": 1 if bad else 0, "soft": -1.2 + i},
                "new_hard": 1 if bad else 0,
                "out_of_slack": i,
                "near": "cl-" + ("a" * 45 if long else "ab12cd34ef"),
            }
        )
    card = stage_card(long=long)
    card.update(
        {
            "step_id": "fl:cl-3f9a0c2d1e:1",
            "phase": "floor",
            "candidates": cands,
            "answers": ["choose", "retry", "split", "skip"],
            "attempt": attempt,
            "default": "choose" if first_ok < n_cands else ("retry" if attempt < 3 else "split"),
        }
    )
    card.pop("local", None)
    return card


def fill_card(*, attempt: int = 1) -> JsonDict:
    return {
        "step_id": "fi:loose:1",
        "n": 80,
        "of": 87,
        "phase": "fill",
        "status": "ready",
        "answers": ["accept", "retry", "skip"],
        "default": "accept",
        "attempt": attempt,
        "needs_person": False,
    }


def card_set() -> list[JsonDict]:
    """Cards over every phase, incl. worst-case sizes and a 1000-part board's cluster."""
    out = [
        stage_card(),
        stage_card(hard=2),
        stage_card(hard=2, attempt=3),
        stage_card(hard=2, attempt=3, parts=2),
        stage_card(long=True, parts=1000),
        floor_card(),
        floor_card(first_ok=5),
        floor_card(first_ok=5, attempt=3),
        floor_card(long=True),
        fill_card(),
        fill_card(attempt=3),
    ]
    return out


def steps_lines(cards: Sequence[JsonDict], *, summary: JsonDict | None = None) -> str:
    header = {
        "schema": "copperlint/assembly-steps@0",
        "kind": "header",
        "source": "record",
        "prompt_version": 1,
    }
    lines = [json.dumps(header)]
    for c in cards:
        menu = ap.build_menu(c)
        lines.append(
            json.dumps(
                {
                    "kind": "step",
                    "step_id": c["step_id"],
                    "phase": c["phase"],
                    "card": c,
                    "summary": summary if summary is not None else SUMMARY,
                    "default": ap.default_index(c, menu),
                    "menu": [m.as_json() for m in menu],
                }
            )
        )
    return "\n".join(lines) + "\n"
