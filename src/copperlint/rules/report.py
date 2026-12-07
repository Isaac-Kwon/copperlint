"""Report assembly helpers: ids, ordering, unit conversion, hashing, envelope and paging.

Numbers are computed in integers; the only divisions are the final unit conversions and one
``round_cost`` per reported cost, exactly as the report schema's rounding rule states.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final

from copperlint import __version__
from copperlint.core.units import mdeg_to_deg, nm2_to_mm2, nm_to_mm
from copperlint.rules.base import Unit

REPORT_SCHEMA: Final = "copperlint/report@0"
TOP_K: Final = 10
DEFAULT_PAGE_LIMIT: Final = 5
TIER_ORDER: Final = {"HARD": 0, "SOFT": 1}
PRIORITY_ORDER: Final = {"P1": 0, "P2": 1, "P3": 2}
Report = dict[str, Any]


class DuplicateViolationId(ValueError):
    """Two findings share an id; the rule must give them different discriminators."""


def violation_id(rule: str, ids: Sequence[str], discriminator: str) -> str:
    """``<rule>:`` + first 12 hex of sha256 over rule, sorted ids and discriminator. Independent of values."""
    payload = "\x1f".join([rule, *sorted(ids), discriminator])
    return f"{rule}:{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:12]}"


def convert_measure(value: int, unit: Unit) -> float | int:
    """Base units to report units: nm to mm, nm2 to mm2, mdeg to deg, ppm to ratio; counts stay ints."""
    if unit == "mm":
        return nm_to_mm(value)
    if unit == "mm2":
        return nm2_to_mm2(value)
    if unit == "deg":
        return mdeg_to_deg(value)
    if unit == "ratio":
        return value / 1_000_000
    return int(value)


def sort_key(item: Mapping[str, Any]) -> tuple[int, int, float, str]:
    """Report order: tier, priority (none last), magnitude or cost descending, id ascending."""
    tier = item["tier"]
    magnitude = item["magnitude_mm"] if tier == "HARD" else item["cost"]
    return (
        TIER_ORDER[tier],
        PRIORITY_ORDER.get(item.get("priority", ""), len(PRIORITY_ORDER)),
        -float(magnitude),
        item["id"],
    )


def body_bytes(body: Mapping[str, Any]) -> bytes:
    return json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def body_hash(body: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(body_bytes(body)).hexdigest()


def make_envelope(
    body: Mapping[str, Any],
    *,
    generated_at: str | None = None,
    iteration: int | None = None,
    session: str | None = None,
) -> dict[str, Any]:
    if generated_at is None:
        generated_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "generated_at": generated_at,
        "iteration": iteration,
        "tool": {"name": "copperlint", "version": __version__},
        "body_hash": body_hash(body),
        "session": session,
    }


def score_key(summary: Mapping[str, Any]) -> tuple[int, float, float]:
    """``(hard, hard_magnitude, soft_cost)``, compared lexicographically, lower is better."""
    return (int(summary["hard"]), float(summary["hard_magnitude"]), float(summary["soft_cost"]))


def page(report: Mapping[str, Any], offset: int, limit: int) -> Report:
    """Same summary, a slice of the violations in report order, and a body hash for the paged body."""
    if offset < 0 or limit < 0:
        raise ValueError("offset and limit must be >= 0")
    body: dict[str, Any] = copy.deepcopy(dict(report["body"]))
    # The slice is taken from the full list, which a report file holds at offset 0.
    full = body["violations"]
    total = int(body["page"]["total"])
    if len(full) != total:
        raise ValueError("page() needs a full report (all violations present)")
    chunk = full[offset : offset + limit]
    end = offset + len(chunk)
    body["violations"] = chunk
    body["page"] = {
        "offset": offset,
        "limit": limit,
        "total": total,
        "next_offset": end if end < total else None,
    }
    envelope = dict(report["envelope"])
    envelope["body_hash"] = body_hash(body)
    return {"schema": report["schema"], "envelope": envelope, "body": body}
