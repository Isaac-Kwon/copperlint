"""Plain-dict views of board state for the UI API and MCP tools (mm / degrees, KiCad board coordinates)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.units import mdeg_to_deg, nm_to_mm

HINT_MAX = 200


def score_view(summary: Mapping[str, Any]) -> dict[str, Any]:
    """``{hard, hard_magnitude_mm, soft_cost}`` from a report summary."""
    return {
        "hard": int(summary["hard"]),
        "hard_magnitude_mm": float(summary["hard_magnitude"]),
        "soft_cost": float(summary["soft_cost"]),
    }


def score_key(score: Mapping[str, Any]) -> tuple[int, float, float]:
    return (int(score["hard"]), float(score["hard_magnitude_mm"]), float(score["soft_cost"]))


def delta_view(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "hard": int(after["hard"]) - int(before["hard"]),
        "hard_magnitude_mm": round(float(after["hard_magnitude_mm"]) - float(before["hard_magnitude_mm"]), 6),
        "soft_cost": round(float(after["soft_cost"]) - float(before["soft_cost"]), 6),
    }


def pose_view(x: int, y: int, rot: int) -> dict[str, float]:
    """KiCad-frame nm / mdeg to the API pose."""
    return {"x_mm": nm_to_mm(x), "y_mm": nm_to_mm(y), "rot_deg": mdeg_to_deg(rot)}


def compact_violation(row: Mapping[str, Any], *, include_ids: bool = False) -> dict[str, Any]:
    """A report violation in the compact agent form (``ids`` / ``nets`` only on request, long hints cut)."""
    out: dict[str, Any] = {
        "id": row["id"],
        "rule": row["rule"],
        "tier": row["tier"],
        "refs": list(row.get("refs", [])),
        "measured": row["measured"],
        "limit": row.get("limit"),
        "unit": row["unit"],
        "hint": str(row.get("hint", "")),
        "fix": [dict(f) for f in row.get("fix", [])],
    }
    if "priority" in row:
        out["prio"] = row["priority"]
    for key in ("at_mm", "magnitude_mm", "cost", "side", "pins"):
        if key in row:
            out[key] = row[key]
    if include_ids:
        out["ids"] = list(row.get("ids", []))
        if "nets" in row:
            out["nets"] = list(row["nets"])
    if len(out["hint"]) > HINT_MAX:
        out["hint"] = out["hint"][: HINT_MAX - 1] + "…"
        out["truncated"] = True
    return out


def violation_diff(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """New / resolved / changed violations between two report bodies (by violation id, report order)."""
    b = {v["id"]: v for v in before}
    a = {v["id"]: v for v in after}
    new = [v for v in after if v["id"] not in b]
    resolved = [v["id"] for v in before if v["id"] not in a]
    changed = [
        {"id": v["id"], "rule": v["rule"], "before": b[v["id"]]["measured"], "after": v["measured"]}
        for v in after
        if v["id"] in b and b[v["id"]]["measured"] != v["measured"]
    ]
    return {
        "counts": {"new": len(new), "resolved": len(resolved), "changed": len(changed)},
        "new": [compact_violation(v) for v in new[:5]],
        "resolved": resolved[:10],
        "changed": changed[:10],
    }


_NAT = re.compile(r"(\d+)")


def natural_key(text: str) -> tuple[Any, ...]:
    """``R2`` before ``R10``."""
    return tuple(int(p) if p.isdigit() else p for p in _NAT.split(text))
