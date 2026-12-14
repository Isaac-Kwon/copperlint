"""Generator interface of the layout patterns (pure; deterministic per input, no RNG, never writes).

A generator turns one ``layout_patterns`` entry into target poses. ``generate`` runs it and enforces what
holds for every kind (frozen parts never move, fixed order); ``screen`` drops the targets that break a HARD
rule; ``to_actions`` writes the rest in the action vocabulary for previews and the offline copy.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, Literal

import numpy as np

from copperlint.core.model import BoardStatic, Placement
from copperlint.core.units import nm_to_mm
from copperlint.intent.evidence import stale_parts
from copperlint.rules.base import Violation
from copperlint.rules.builtin._pattern import SECTION
from copperlint.rules.builtin._prox import as_list, as_map
from copperlint.rules.engine import rule_context
from copperlint.solver.allowed import allowances_of
from copperlint.solver.evaluate import Evaluator

__all__ = [
    "GenOptions",
    "Generator",
    "PatternError",
    "Proposal",
    "Skipped",
    "find_entry",
    "generate",
    "register",
    "require_applicable",
    "screen",
    "to_actions",
]

_FROZEN_REASONS: Final = {"kicad_lock": "locked", "intent_lock": "locked", "anchor": "anchored"}
OUTLINE_RULE: Final = "HARD-OUTLINE"


class PatternError(Exception):
    """A pattern that cannot be generated. ``code`` is a stable service error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Skipped:
    row: int
    ref: str
    reason: str
    """``locked``, ``held``, ``anchored``, ``locked_lead``, ``outside_outline``, ``hard_conflict``,
    ``side_mismatch``, ``missing_member``, ``unresolved`` or ``reference_unplaced``."""


@dataclass(frozen=True, slots=True)
class Proposal:
    entry: str
    kind: str
    moves: tuple[tuple[int, int, int, int], ...]
    """``(row, x_nm, y_nm, rot_mdeg)``, board-local, sorted by footprint key."""
    skipped: tuple[Skipped, ...]
    """Sorted by ``(reason, ref)``."""
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GenOptions:
    channels: tuple[str, ...] = ()
    """Channel ids to apply; empty: all."""
    conflict: Literal["skip", "move"] = "skip"


Generator = Callable[
    [BoardStatic, Placement, Mapping[str, Any], Mapping[str, Any], Mapping[int, str], GenOptions], Proposal
]
"""``(static, placement, intent, entry, frozen, opts)``. ``frozen`` maps a row to why it cannot move."""

_REGISTRY: dict[str, Generator] = {}


def register(kind: str, fn: Generator) -> None:
    if kind in _REGISTRY:
        raise ValueError(f"a generator for {kind} is already registered")
    _REGISTRY[kind] = fn


def find_entry(intent: Mapping[str, Any], entry_id: str) -> Mapping[str, Any]:
    """The entry with ``entry_id``, whatever its status."""
    for raw in as_list(intent.get(SECTION)):
        entry = as_map(raw)
        if entry.get("id") == entry_id:
            return entry
    raise PatternError("unknown_pattern", f"no layout_patterns entry {entry_id}")


def require_applicable(
    static: BoardStatic, intent: Mapping[str, Any], entry_id: str, *, preview: bool
) -> Mapping[str, Any]:
    """The entry, if it may be generated: not stale, and approved unless this is a preview."""
    entry = find_entry(intent, entry_id)
    if not preview and entry.get("status") != "approved":
        raise PatternError("pattern_not_approved", f"{entry_id} is not approved; only a preview may use it")
    if stale_parts(entry, static):
        raise PatternError("pattern_stale", f"a part bound to {entry_id} has changed")
    return entry


def generate(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry_id: str,
    frozen: Mapping[int, str],
    opts: GenOptions | None = None,
) -> Proposal:
    """Run the generator of the entry's kind. Approval is the caller's check (``require_applicable``).

    Whatever the generator returns, a frozen row is not moved (it is listed in ``skipped``), a target equal
    to the current pose is left out, and moves and skips are in their fixed order."""
    entry = find_entry(intent, entry_id)
    kind = str(entry.get("kind"))
    fn = _REGISTRY.get(kind)
    if fn is None:
        raise PatternError("pattern_unsupported", f"no generator for {kind} entries")
    raw = fn(static, placement, intent, entry, frozen, opts or GenOptions())
    fps = static.footprints
    moves: list[tuple[int, int, int, int]] = []
    skipped = set(raw.skipped)
    for row, x, y, rot in raw.moves:
        why = frozen.get(row)
        if why is None and bool(placement.locked[row]):
            why = "kicad_lock"
        if why is not None:
            if not any(s.row == row for s in raw.skipped):
                skipped.add(Skipped(row, fps[row].ref, _FROZEN_REASONS.get(why, why)))
        elif (x, y, rot) != (int(placement.x[row]), int(placement.y[row]), int(placement.rot[row])):
            moves.append((row, x, y, rot))
    return replace(raw, moves=_by_key(static, moves), skipped=_ordered(skipped))


def _by_key(
    static: BoardStatic, moves: Sequence[tuple[int, int, int, int]]
) -> tuple[tuple[int, int, int, int], ...]:
    return tuple(sorted(moves, key=lambda m: static.footprints[m[0]].key))


def _ordered(skipped: set[Skipped]) -> tuple[Skipped, ...]:
    return tuple(sorted(skipped, key=lambda s: (s.reason, s.ref, s.row)))


def _hard_violations(ev: Evaluator, placement: Placement) -> list[Violation]:
    out: list[Violation] = []
    allowances = allowances_of(ev.static, ev.intent, ev.ruleset)
    for act in ev.actives:
        if act.rule.tier != "HARD" or act.status != "ran":
            continue
        ctx = rule_context(act, ev.fab, ev.facts)
        found = act.rule.violations(ev.static, placement, ev.routing, ev.intent, ctx)
        if ctx.not_applicable_reason is None:
            out += allowances.split(found)[0]
    return out


def screen(ev: Evaluator, proposal: Proposal, conflict: Literal["skip", "move"] = "skip") -> Proposal:
    """Drop the moves whose target is not a legal site among the parts that stay.

    A target off the outline is skipped ``outside_outline``. A target that takes part in a HARD violation
    with no other moved part is skipped ``hard_conflict``, unless ``conflict`` is ``move``. Violations among
    moved parts are left to the HARD gate of the transaction. A dropped part stays where it is, so the check
    repeats until nothing more is dropped. ``ev`` is not changed."""
    static, start = ev.static, ev.placement
    keys = [fp.key for fp in static.footprints]
    before = {(v.rule, v.ids, v.discriminator) for v in _hard_violations(ev, start)}
    moves = list(proposal.moves)
    skipped = set(proposal.skipped)
    while moves:
        x, y, rot = np.array(start.x), np.array(start.y), np.array(start.rot)
        for row, mx, my, mrot in moves:
            x[row], y[row], rot[row] = mx, my, mrot
        found = _hard_violations(ev, replace(start, x=x, y=y, rot=rot))
        moving = {keys[m[0]] for m in moves}
        drop: dict[int, str] = {}
        for v in found:
            mine = sorted(moving.intersection(v.ids))
            if len(mine) != 1:
                continue
            row = static.index[mine[0]]
            if v.rule == OUTLINE_RULE:
                drop[row] = "outside_outline"
            elif conflict == "skip" and (len(v.ids) > 1 or (v.rule, v.ids, v.discriminator) not in before):
                drop.setdefault(row, "hard_conflict")
        if not drop:
            break
        skipped.update(Skipped(r, static.footprints[r].ref, why) for r, why in drop.items())
        moves = [m for m in moves if m[0] not in drop]
    return replace(proposal, moves=tuple(moves), skipped=_ordered(skipped))


def to_actions(static: BoardStatic, proposal: Proposal) -> list[dict[str, Any]]:
    """The moves as ``move_to`` actions in KiCad board coordinates (mm, degrees)."""
    ox, oy = static.origin
    return [
        {
            "tool": "move_to",
            "args": {
                "id": static.footprints[row].key,
                "x_mm": nm_to_mm(x + ox),
                "y_mm": nm_to_mm(y + oy),
                "rot_deg": rot / 1000,
            },
        }
        for row, x, y, rot in proposal.moves
    ]
