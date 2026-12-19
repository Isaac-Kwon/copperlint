"""Corrections: a person's moves after which a finding near the moved parts went against them.

Pure functions over report bodies and session-log records (no file or network access). The rows are a
guess (``heuristic``): a finding that rose after a move may have nothing to do with it. They stay on the
machine: they are read from, and answered into, the board's own session logs.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

NEAR_NM = 1_000_000
MAX_FINDINGS = 50
ANSWERS = ("rule_wrong", "special", "later")

# a moved part: its origin (x, y), int nanometres in the report's frame, before and after the move
Moved = Mapping[str, tuple[tuple[int, int], tuple[int, int]]]


def _value(v: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"measured": v.get("measured")}
    key = "magnitude_mm" if v.get("tier") == "HARD" else "cost"
    out[key] = v.get(key)
    return out


def _at_nm(v: Mapping[str, Any]) -> tuple[int, int] | None:
    at: Any = v.get("at_mm")
    try:
        x, y = at
        return round(float(x) * 1_000_000), round(float(y) * 1_000_000)
    except (TypeError, ValueError):
        return None


def _near(v: Mapping[str, Any], moved: Moved) -> bool:
    ids: Sequence[str] = v.get("ids") or ()
    if moved.keys() & set(ids):
        return True
    at = _at_nm(v)
    if at is None:
        return False
    limit = NEAR_NM * NEAR_NM
    for old, new in moved.values():
        for ox, oy in (old, new):
            if (at[0] - ox) ** 2 + (at[1] - oy) ** 2 <= limit:
                return True
    return False


def findings_near(
    before_body: Mapping[str, Any], after_body: Mapping[str, Any], moved: Moved
) -> tuple[list[dict[str, Any]], int]:
    """Findings that name a moved part or lie within 1 mm of a moved origin (before or after), in either
    report: ``({id, rule, tier, ids, refs, at_mm, before, after}, ...)`` sorted by id, at most 50, and how
    many more there were."""
    old = {v["id"]: v for v in before_body.get("violations", ())}
    new = {v["id"]: v for v in after_body.get("violations", ())}
    out: list[dict[str, Any]] = []
    for vid in sorted(old.keys() | new.keys()):
        b, a = old.get(vid), new.get(vid)
        if not any(v is not None and _near(v, moved) for v in (b, a)):
            continue
        v = a if a is not None else b
        assert v is not None
        out.append(
            {
                "id": vid,
                "rule": v.get("rule"),
                "tier": v.get("tier"),
                "ids": list(v.get("ids") or ()),
                "refs": list(v.get("refs") or ()),
                "at_mm": v.get("at_mm"),
                "before": None if b is None else _value(b),
                "after": None if a is None else _value(a),
            }
        )
    return out[:MAX_FINDINGS], max(0, len(out) - MAX_FINDINGS)


def _worse(f: Mapping[str, Any]) -> bool:
    key = "magnitude_mm" if f.get("tier") == "HARD" else "cost"
    try:
        return float(f["after"][key]) > float(f["before"][key])
    except (KeyError, TypeError, ValueError):
        return False


def scan(
    files: Sequence[tuple[str, Sequence[Mapping[str, Any]]]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """``(rows, near)``: the rows (newest first) and, per rule, the near findings that did not go against."""
    answers: dict[str, Mapping[str, Any]] = {}
    rows: list[dict[str, Any]] = []
    near: dict[str, int] = {}
    for stem, records in sorted(files, key=lambda f: f[0]):
        seen: set[str] = set()
        for rec in records:
            if rec.get("event") in ("correction_answer", "correction_undo") and isinstance(
                rec.get("row"), str
            ):
                answers[rec["row"]] = rec  # files and records arrive oldest first: the last one wins
                continue
            if rec.get("event") != "person_move":
                continue
            for f in rec.get("findings") or ():
                vid = str(f.get("id"))
                before, after = f.get("before"), f.get("after")
                kind: str | None = None
                if before is None and after is not None:
                    kind = "reappeared" if vid in seen else "new"
                elif before is not None and after is not None and _worse(f):
                    kind = "worse"
                if after is not None or before is not None:
                    seen.add(vid)
                if kind is None:
                    rule = str(f.get("rule"))
                    near[rule] = near.get(rule, 0) + 1
                    continue
                rows.append(
                    {
                        "id": f"{stem}:{rec.get('seq')}:{vid}",
                        "stem": stem,
                        "seq": rec.get("seq"),
                        "violation": vid,
                        "rule": f.get("rule"),
                        "tier": f.get("tier"),
                        "kind": kind,
                        "via": rec.get("via"),
                        "actor": rec.get("actor"),
                        "t": rec.get("t"),
                        "moved_ids": [i for i in rec.get("ids") or () if i in (f.get("ids") or ())],
                        "refs": list(rec.get("refs") or ()),
                        "finding_refs": list(f.get("refs") or ()),
                        "at_mm": f.get("at_mm"),
                        "before": before,
                        "after": after,
                        "heuristic": True,
                        "answer": None,
                    }
                )
    for r in rows:
        rec = answers.get(r["id"])
        r["answer"] = _answer_view(rec)
        if rec is not None and rec.get("event") == "correction_undo":
            r["undone"] = {"by": rec.get("by"), "t": rec.get("t"), "entries": list(rec.get("entries") or ())}
    rows.reverse()
    return rows, near


def _answer_view(rec: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if rec is None or rec.get("event") == "correction_undo":
        return None
    out: dict[str, Any] = {"answer": rec.get("answer"), "by": rec.get("by"), "t": rec.get("t")}
    for k in ("entries", "refused"):
        if rec.get(k):
            out[k] = rec[k]
    return out


def rows(files: Sequence[tuple[str, Sequence[Mapping[str, Any]]]]) -> list[dict[str, Any]]:
    """One row per (event, finding) that went against: SOFT cost or HARD magnitude rose (``worse``), or it
    was absent before and present after (``new``; ``reappeared`` when seen earlier in that file). Newest
    first. Row id ``<log file stem>:<seq>:<violation id>``."""
    return scan(files)[0]


def by_rule(
    rows_: Sequence[Mapping[str, Any]], near: Mapping[str, int] | None = None
) -> dict[str, dict[str, int]]:
    """Per rule, sorted: findings near a move that did not go against (``near``, from ``scan``), the rows
    (``against``), each answer, and the rows with none (``open``)."""
    out: dict[str, dict[str, int]] = {}

    def slot(rule: str) -> dict[str, int]:
        return out.setdefault(
            rule, {"near": 0, "against": 0, "rule_wrong": 0, "special": 0, "later": 0, "open": 0}
        )

    for rule, n in (near or {}).items():
        slot(rule)["near"] += n
    for r in rows_:
        s = slot(str(r.get("rule")))
        s["against"] += 1
        ans = r.get("answer")
        key: Any = ans.get("answer") if isinstance(ans, Mapping) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        s[key if key in ANSWERS else "open"] += 1
    return {k: out[k] for k in sorted(out)}


def report_json(value: object) -> str:
    """Byte-stable JSON for a ``by_rule`` result."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))
