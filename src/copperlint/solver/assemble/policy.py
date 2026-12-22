"""Default policy (no LLM): decide what to answer for one card (pure, deterministic).

``decide(card)`` reads these fields of a plain mapping (the runner builds the card; missing fields count as
zero / false):

* ``phase``: ``anchor`` | ``stage`` | ``floor`` | ``compact`` | ``fill`` | ``refine`` | ``hand`` (always
  ``stop``: a person places the group);
  ``blocked``: a block reason or falsy;
  ``attempts``: failed answers so far on this cluster;
* every phase has the same cap: after ``MAX_ATTEMPTS`` failed answers (retries or steps the HARD gate rolled
  back) a stage or floor goes on to split or skip, never to accept or choose again;
* ``time_capped`` / ``out_of_budget``: the step was cut by its wall-clock safety stop (rare; the result is not
  reproducible) or ran out of its work budget of candidates. Only such a step is retried: a step that ended on
  its own gives the same kind of answer again (another seed rarely helps), so the policy goes on to split or
  skip at once;
* stage: ``local_hard`` (count), ``members`` (count), ``kind`` (``leaf`` | ``block``);
* floor: ``candidates``: list of ``{"index", "new_hard", "d_hard"}``; ``has_children``; ``evicted``: the
  candidates already pushed placed parts aside (a floor without a free site is retried once that way; a
  card without the field is retried at most ``MAX_ATTEMPTS`` times);
* fill: ``new_hard``: HARD findings among the moved parts that were not there before; ``with_slack``: the
  fill already let the placed bodies loosen; ``region_full``: regions that had no room for every part they
  hold (the fill never puts a part outside its region): a person decides.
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


def _cut(card: Mapping[str, Any]) -> bool:
    return bool(card.get("time_capped")) or bool(card.get("out_of_budget"))


def decide(card: Mapping[str, Any]) -> Answer:
    blocked = card.get("blocked")
    if blocked:
        return Answer("stop", None, str(blocked))
    phase = card.get("phase")
    attempts = _int(card, "attempts")
    if phase == "hand":  # a group a person places: the policy never answers it
        return Answer("stop", None, "a person places this group")
    if phase in ("anchor", "compact", "refine"):
        return Answer("accept")
    if phase == "fill":
        if card.get("region_full"):
            return Answer("stop", None, "a region has no room for every part it holds")
        if _int(card, "new_hard") > 0 and not card.get("with_slack"):
            return Answer("retry", None, "new HARD findings; retry with the placed bodies loosened")
        return Answer("accept")
    if phase == "stage":
        if _int(card, "local_hard") == 0 and attempts < MAX_ATTEMPTS:
            return Answer("accept")
        if attempts < MAX_ATTEMPTS and _cut(card) and card.get("kind") != "block":
            # a block is not retried: its children are staged bodies already, so splitting it (they go to
            # the floor one by one) is cheaper than another capped run over all of them
            return Answer("retry", None, "local HARD findings in a cut run")
        if card.get("kind") == "block" or _int(card, "members") >= SPLIT_MIN_MEMBERS:
            return Answer("split", None, "still HARD")
        return Answer("skip", None, "still HARD")
    if phase == "floor":
        for c in card.get("candidates") or ():
            if _int(c, "new_hard") == 0 and _int(c, "d_hard") <= 0 and attempts < MAX_ATTEMPTS:
                return Answer("choose", _int(c, "index"))
        if not card.get("evicted") and attempts < MAX_ATTEMPTS:
            return Answer("retry", None, "no free site; retry pushing the placed parts in the way aside")
        if attempts < MAX_ATTEMPTS and _cut(card):
            return Answer("retry", None, "no candidate without new HARD findings in a cut run")
        if card.get("has_children"):
            return Answer("split", None, "no candidate")
        return Answer("skip", None, "no candidate")
    return Answer("stop", None, f"unknown phase {phase!r}")
