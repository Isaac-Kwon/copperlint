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
    "review": {"state": "none", "by": None, "at": None},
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
    *,
    hard: int = 0,
    attempt: int = 1,
    parts: int = 9,
    kind: str = "converter",
    long: bool = False,
    capped: bool | None = None,
) -> JsonDict:
    """A stage card. ``capped``: the staging run was cut by its time cap; by default a card with local HARD
    before its last attempt is (the case the policy retries), so ``capped=False`` gives a run that ended on
    its own and goes on to split or skip. A block is never retried: it is split. ``attempt`` counts the step
    being asked, so the policy has seen ``attempt - 1`` failed answers and caps at three of them."""
    answers = ["accept", "retry", "split", "skip"]
    if capped is None:
        capped = hard > 0 and attempt <= 3
    retry = attempt <= 3 and capped and kind != "block"
    if hard == 0 and attempt <= 3:
        default = "accept"
    else:
        default = "retry" if retry and hard > 0 else ("split" if parts >= 3 or kind == "block" else "skip")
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
        "time_capped": capped,
    }


def floor_card(
    *, n_cands: int = 5, attempt: int = 1, first_ok: int = 1, long: bool = False, capped: bool = False
) -> JsonDict:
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
            # a floor without a free site is retried once, pushing placed parts aside (attempt 2 on)
            "default": (
                "choose"
                if first_ok < n_cands and attempt <= 3
                else ("retry" if attempt == 1 or (capped and attempt <= 3) else "split")
            ),
            "time_capped": capped,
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
    out += eval_cards()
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


def _stage_n(i: int, hard: int, attempt: int, parts: int, kind: str, blocked: str = "") -> JsonDict:
    c = stage_card(hard=hard, attempt=attempt, parts=parts, kind=kind, capped=hard > 0 and i % 3 != 0)
    c["step_id"] = f"st:cl-{i:04x}c0de:{attempt}"
    c["n"] = 3 + i
    cl = c["cluster"]
    cl["id"] = f"cl-{i:04x}c0de"
    cl["label"] = (
        "U" + str(i % 9 + 1) + " " + ("LDO", "ADS8688", "STM32", "OPA2188", "TPS62", "DAC8568")[i % 6]
    )
    cl["domain"] = ("analog", "digital", "power", "mixed")[i % 4]
    cl["slack_mm"] = 0.5 + (i % 4) * 0.5
    cl["ext_nets"] = [("VDD", "SCLK", "AIN0", "REFIO", "CS", "GND_A")[(i + k) % 6] for k in range(1 + i % 6)]
    if hard:
        c["local"]["by_rule"] = {"PROX-DECAP": 0.3 + hard, "CLEAR-BODY": float(hard)}
    if blocked:
        c["blocked"] = blocked
    return c


def _floor_n(
    i: int, n_cands: int, good: tuple[int, ...], attempt: int, children: bool, capped: bool = False
) -> JsonDict:
    """Candidates in ``good`` add no HARD; the others add one (new HARD 1) or raise the HARD count."""
    c = floor_card(n_cands=n_cands, attempt=attempt, capped=capped)
    c["step_id"] = f"fl:cl-{i:04x}f100:{attempt}"
    c["n"] = 30 + i
    c["cluster"]["id"] = f"cl-{i:04x}f100"
    c["cluster"]["label"] = "U" + str(i % 9 + 1) + " " + ("LDO", "XTAL", "BUCK", "OPA2188")[i % 4]
    for k, cand in enumerate(c["candidates"]):
        ok = k in good
        cand["new_hard"] = 0 if ok else 1 + k % 2
        cand["d"]["hard"] = 0 if ok else (1 if k % 2 else 2)
        cand["d"]["soft"] = round(-1.5 + 0.7 * ((k * 3 + i) % 5), 1)
        cand["at_mm"] = [100.0 + 7 * k + i, 40.0 + i]
        cand["rot_deg"] = 90 * ((k + i) % 4)
    if i % 5 == 0 and n_cands > 1:
        # a candidate with new HARD 0 whose HARD change still goes up (not acceptable)
        c["candidates"][0]["new_hard"] = 0
        c["candidates"][0]["d"]["hard"] = 1
    answers = ["choose", "retry", "skip"] + (["split"] if children else [])
    c["answers"] = [a for a in ("choose", "retry", "split", "skip") if a in answers]
    pol = {
        "phase": "floor",
        "attempts": attempt - 1,
        "evicted": attempt > 1,
        "time_capped": capped,
        "has_children": children,
        "candidates": [
            {"index": x["i"], "new_hard": x["new_hard"], "d_hard": x["d"]["hard"]} for x in c["candidates"]
        ],
    }
    from copperlint.solver.assemble import policy

    c["default"] = policy.decide(pol).action
    return c


def eval_cards() -> list[JsonDict]:
    """About 60 made-up cards for the small-model evaluation: stage, floor, fill, with hard cases."""
    out: list[JsonDict] = []
    # stage: local HARD 0 (accept), local HARD above 0 on attempts 1-2 (retry), at 3 (split / skip)
    i = 0
    for hard, attempt, parts, kind in (
        (0, 1, 9, "converter"),
        (0, 1, 3, "leaf"),
        (0, 2, 5, "leaf"),
        (0, 3, 4, "block"),
        (0, 1, 1, "leaf"),
        (0, 1, 7, "block"),
        (0, 2, 2, "leaf"),
        (0, 1, 6, "converter"),
        (1, 1, 4, "leaf"),
        (1, 1, 2, "leaf"),
        (2, 1, 9, "converter"),
        (3, 1, 5, "block"),
        (1, 2, 3, "leaf"),
        (2, 2, 6, "leaf"),
        (4, 2, 8, "block"),
        (2, 3, 5, "leaf"),
        (1, 3, 2, "leaf"),
        (3, 3, 8, "block"),
        (1, 3, 3, "leaf"),
        (5, 3, 1, "leaf"),
        (0, 4, 5, "leaf"),
        (2, 4, 2, "leaf"),
        (2, 1, 1, "leaf"),
        (1, 1, 8, "leaf"),
    ):
        i += 1
        out.append(_stage_n(i, hard, attempt, parts, kind))
    # floor: first candidate fine / a later one fine / none fine; attempts 1-3; split offered or not
    for n_cands, good, attempt, children in (
        (3, (0, 1, 2), 1, True),
        (4, (0,), 1, False),
        (5, (1, 3), 1, True),
        (3, (1,), 2, False),
        (4, (2, 3), 1, True),
        (5, (4,), 1, False),
        (3, (2,), 3, True),
        (2, (1,), 1, True),
        (5, (3,), 2, True),
        (4, (), 1, True),
        (3, (), 1, False),
        (5, (), 2, True),
        (2, (), 2, False),
        (4, (), 3, True),
        (3, (), 3, False),
        (5, (), 3, True),
        (4, (3,), 3, False),
        (3, (0, 2), 2, False),
        (5, (2,), 1, False),
        (2, (), 1, True),
        (4, (1,), 1, True),
        (5, (), 1, False),
        (3, (1,), 3, False),
        (4, (0, 3), 2, True),
        (4, (), 2, True),
        (3, (), 3, True),
        (5, (), 2, False),
        (3, (2,), 4, True),
    ):
        i += 1
        # a floor with no free site that is cut short is retried again (cut cards: every third one)
        out.append(_floor_n(i, n_cands, good, attempt, children, capped=not good and i % 3 == 0))
    for a in (1, 1, 1, 2, 2, 3, 1, 2, 3, 1, 1, 2):
        i += 1
        f = fill_card(attempt=a)
        f["step_id"] = f"fi:loose:{i}"
        f["n"] = 60 + i
        out.append(f)
    for why in ("held", "no_outline", "no_plan"):
        i += 1
        out.append(_stage_n(i, 0, 1, 4, "leaf", blocked=why))
    return out
