"""Default policy (no LLM): decide what to answer for one card (pure, deterministic).

``decide(card)`` reads these fields of a plain mapping (the runner builds the card; missing fields count as
zero / false):

* ``phase``: ``stage`` | ``floor`` | ``fill``; ``blocked``: a block reason or falsy; ``attempts``: failed
  answers so far on this cluster;
* stage: ``local_hard`` (count), ``members`` (count), ``kind`` (``leaf`` | ``block``);
* floor: ``candidates``: list of ``{"index", "new_hard", "d_hard"}``; ``has_children``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

__all__ = ["MAX_ATTEMPTS", "Answer", "decide"]

MAX_ATTEMPTS: Final = 3
SPLIT_MIN_MEMBERS: Final = 3


@dataclass(frozen=True, slots=True)
class Answer:
    action: str
    """``accept`` | ``retry`` | ``split`` | ``skip`` | ``choose`` | ``stop``."""
    candidate: int | None = None
    reason: str = ""


def _int(card: Mapping[str, Any], name: str) -> int:
    v = card.get(name, 0)
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def decide(card: Mapping[str, Any]) -> Answer:
    blocked = card.get("blocked")
    if blocked:
        return Answer("stop", None, str(blocked))
    phase = card.get("phase")
    attempts = _int(card, "attempts")
    if phase == "fill":
        return Answer("accept")
    if phase == "stage":
        if _int(card, "local_hard") == 0:
            return Answer("accept")
        if attempts < MAX_ATTEMPTS:
            return Answer("retry", None, "local HARD findings")
        if card.get("kind") == "block" or _int(card, "members") >= SPLIT_MIN_MEMBERS:
            return Answer("split", None, "still HARD after retries")
        return Answer("skip", None, "still HARD after retries")
    if phase == "floor":
        for c in card.get("candidates") or ():
            if _int(c, "new_hard") == 0 and _int(c, "d_hard") <= 0:
                return Answer("choose", _int(c, "index"))
        if attempts < MAX_ATTEMPTS:
            return Answer("retry", None, "no candidate without new HARD findings")
        if card.get("has_children"):
            return Answer("split", None, "no candidate")
        return Answer("skip", None, "no candidate")
    return Answer("stop", None, f"unknown phase {phase!r}")
