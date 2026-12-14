"""Placer constraint of the array and mirror patterns: an entry whose channels already agree moves as one
rigid body (origin free, the arrangement fixed). A search restriction only, never a cost term.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin.sym_channel import SymChannel
from copperlint.solver.patterns.array import on_board
from copperlint.solver.place.config import BodySpec
from copperlint.solver.place.constraints import intent_groups

__all__ = ["pattern_bodies"]


def pattern_bodies(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    existing: Sequence[BodySpec] = (),
) -> tuple[tuple[BodySpec, ...], tuple[str, ...]]:
    """One body ``pattern:<id>`` per approved array / mirror entry that may be held rigid, and a note for
    every entry or part left out. Parts of ``existing`` bodies and of approved ``macro`` groups are not
    taken: a body over them would drop the macro, and with it the freeze of a locked partner."""
    fps = static.footprints
    taken = {key for body in existing for key in (body.lead, *body.members)}
    taken |= {fps[r].key for g in intent_groups(static, intent) if g.macro for r in g.members}
    rule = SymChannel()
    bodies: list[BodySpec] = []
    notes: list[str] = []
    for entry in pat.pattern_entries(static, intent, pat.TABLE_KINDS):
        eid = str(entry.get("id", ""))
        table, unresolved = pat.channel_table(static, intent, entry)
        if table is None or unresolved:
            notes.append(f"{eid}: not held rigid, the channel table does not resolve")
            continue
        lead = table.lead_row(table.reference)
        if lead is None or not on_board(placement, lead):
            notes.append(f"{eid}: not held rigid, the reference channel is not placed")
            continue
        alone = {**intent, pat.SECTION: [entry]}
        if rule.violations(static, placement, Routing(), alone, RuleContext(rule.id, 1.0, {})):
            notes.append(f"{eid}: not held rigid, the channels differ; run apply_pattern first")
            continue
        keys = {fps[r].key for k in range(len(table.rows)) for _, r in table.members(k)}
        members = tuple(sorted(keys - taken))
        if keys & taken:
            notes.append(
                f"{eid}: {len(keys & taken)} part(s) already belong to another body or a macro group"
            )
        if fps[lead].key not in members or len(members) < 2:
            notes.append(f"{eid}: not held rigid, too few free parts or the lead is taken")
            continue
        taken.update(members)
        bodies.append(BodySpec(f"pattern:{eid}", fps[lead].key, members))
    return tuple(bodies), tuple(notes)
