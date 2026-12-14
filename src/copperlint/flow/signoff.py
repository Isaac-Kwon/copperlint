"""Sign-off staleness and DRC exclusions. Pure: no file access.

An exclusion is matched to a DRC item by its id while the item is still the same one; the id's occurrence
counter depends on KiCad's item order, so an exclusion whose id is gone (or now names another item) is matched
again on ``(type, sorted refs, sorted item uuids)``. What matches nothing is stale.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

BOARD_CHANGED: Final = "board_or_intent_changed"
ATTESTATIONS_CHANGED: Final = "attestations_changed"


@dataclass(frozen=True, slots=True)
class Signoff:
    """A person's sign-off of one board state."""

    by: str
    at: str
    state_hash: str
    attestations_hash: str
    counts: Mapping[str, float] = field(default_factory=lambda: {})
    note: str = ""


@dataclass(frozen=True, slots=True)
class DrcExclusion:
    """A DRC item a person set aside. ``items`` are KiCad item uuids."""

    id: str
    type: str
    refs: tuple[str, ...]
    items: tuple[str, ...]
    by: str
    at: str
    reason: str


def stale_reason(signoff: Signoff, state_hash: str, attestations_hash: str) -> str | None:
    """Why ``signoff`` no longer holds; ``None`` while it does."""
    if signoff.state_hash != state_hash:
        return BOARD_CHANGED
    if signoff.attestations_hash != attestations_hash:
        return ATTESTATIONS_CHANGED
    return None


def drc_items(violations: Sequence[Mapping[str, Any]], details: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The imported DRC items: ``violations`` of ``run_drc`` with the type and item uuids from its details."""
    info: Mapping[str, Any] = details.get("items", {})
    out: list[dict[str, Any]] = []
    for v in violations:
        d: Mapping[str, Any] = info.get(str(v["id"]), {})
        out.append(
            {
                "id": str(v["id"]),
                "type": str(d.get("type", v.get("rule", ""))),
                "tier": str(v.get("tier", "")),
                "refs": sorted(str(r) for r in v.get("refs", [])),
                "items": sorted(str(u) for u in d.get("uuids", [])),
                "hint": str(v.get("hint", "")),
            }
        )
    return out


def _key(
    kind: str, refs: Sequence[str], items: Sequence[str]
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    return (kind, tuple(sorted(refs)), tuple(sorted(items)))


def match_exclusions(
    items: Sequence[Mapping[str, Any]], exclusions: Sequence[DrcExclusion]
) -> tuple[dict[str, DrcExclusion], list[DrcExclusion]]:
    """``(item id -> exclusion, stale exclusions)``; each exclusion takes at most one item."""
    keys = {str(i["id"]): _key(str(i["type"]), i["refs"], i["items"]) for i in items}
    matched: dict[str, DrcExclusion] = {}
    rest: list[DrcExclusion] = []
    for x in sorted(exclusions, key=lambda x: x.id):
        if x.id not in matched and keys.get(x.id) == _key(x.type, x.refs, x.items):
            matched[x.id] = x
        else:
            rest.append(x)
    stale: list[DrcExclusion] = []
    for x in rest:
        want = _key(x.type, x.refs, x.items)
        found = next((i for i, k in sorted(keys.items()) if k == want and i not in matched), None)
        if found is None:
            stale.append(x)
        else:
            matched[found] = x
    return matched, stale


def open_hard(items: Sequence[Mapping[str, Any]], exclusions: Sequence[DrcExclusion]) -> tuple[int, int]:
    """``(HARD items not excluded, HARD items excluded)``."""
    matched, _ = match_exclusions(items, exclusions)
    hard = [str(i["id"]) for i in items if i["tier"] == "HARD"]
    excluded = sum(1 for i in hard if i in matched)
    return len(hard) - excluded, excluded
