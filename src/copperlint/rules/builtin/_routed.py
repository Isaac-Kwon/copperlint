"""Helpers shared by the routing-stage rules (copper symmetry, track width). Pure; no I/O."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.copper import CopperModel, PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import RuleContext
from copperlint.rules.tokens import resolve_token


def copper_of(ctx: RuleContext, static: BoardStatic, placement: Placement, routing: Routing) -> CopperModel:
    """The run's shared copper model; a private one when the caller gave none (tests, tools)."""
    if isinstance(ctx.copper, CopperModel):
        return ctx.copper
    return CopperModel(static, placement, routing)


def pad_ref_of_pin(
    static: BoardStatic, intent: Mapping[str, Any], token: str
) -> tuple[PadRef | None, str | None]:
    """Pad of an intent pin token ``<component>.<pad>`` (pad number first, then pin function), or the reason
    it names no single pad. A component alias or reference may itself contain dots, so every split is tried
    from the right."""
    why = f"pin {token!r} does not name a pad"
    for cut in [i for i, ch in enumerate(token) if ch == "."][::-1]:
        comp, pin = token[:cut], token[cut + 1 :]
        row = resolve_token(static, intent, comp)
        if row is None:
            continue
        fp = static.footprints[row]
        by_number = [i for i, p in enumerate(fp.pads) if p.number == pin]
        found = by_number or [i for i, p in enumerate(fp.pads) if p.pinfunction == pin]
        if len(found) == 1:
            return PadRef(row, found[0]), None
        if found:  # several pads of one pin (a split exposed pad): the first is the representative
            return PadRef(row, found[0]), None
    return None, why
