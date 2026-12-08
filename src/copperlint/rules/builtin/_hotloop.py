# ruff: noqa: E501
"""The copper paths of ``hot_loops`` entries, for the rules that judge the loop's layer use (PWR-LOOP-VIA,
PWR-LOOP-IMAGE). One path per hop between two parts on one net; hops inside a part carry no copper. Pure."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel, PadRef
from copperlint.copper.values import CopperPath
from copperlint.core.model import BoardStatic
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin.loop_area import pads_of_token

KINDS = ("main", "gate", "bootstrap", "snubber", "dclink", "clamp")


@dataclass(frozen=True, slots=True)
class LoopCopper:
    id: str
    kind: str
    row: int
    """Footprint row of the loop's first pin (the finding's part)."""
    paths: tuple[CopperPath, ...]
    complete: bool
    at: tuple[int, int]
    """Centre of the loop's first pad."""


def read_loop_copper(
    model: CopperModel,
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    rule_id: str,
    kinds: tuple[str, ...] = KINDS,
) -> tuple[list[LoopCopper], int]:
    """``(loops, entries read)``: every approved hot loop of one of ``kinds`` whose pins resolve. A hop
    without a copper path makes the loop incomplete (listed in the unknowns)."""
    resolver = px.Resolver(static, intent)
    out: list[LoopCopper] = []
    entries = 0
    for entry in sorted(approved(intent, "hot_loops"), key=lambda e: str(e.get("id", ""))):
        kind = str(entry.get("kind", "main"))
        if kind not in kinds:
            continue
        eid = str(entry.get("id", ""))
        entries += 1
        terms: list[tuple[PadRef, ...]] = []
        ok = True
        for token in px.as_list(entry.get("pins")):
            ref, pad = px.split_pin(str(token))
            row = resolver.row_of_token(ref)
            idx = pads_of_token(static.footprints[row], pad) if row is not None else ()
            if row is None or not idx:
                ctx.unknown("other", f"hot loop {eid}: pin {token} not found")
                ok = False
                break
            terms.append(tuple(PadRef(row, i) for i in idx))
        if not ok or len(terms) < 3:
            continue
        paths: list[CopperPath] = []
        complete = True
        n = len(terms)
        for k in range(n):
            ta, tb = terms[k], terms[(k + 1) % n]
            if {r.fp for r in ta} & {r.fp for r in tb}:
                continue
            na = {model.pad_net(r) for r in ta}
            nb = {model.pad_net(r) for r in tb}
            net = next(iter(na)) if len(na) == 1 and na == nb else None
            if net is None:
                ctx.unknown(
                    f"{rule_id}:hop_not_connected",
                    f"hot loop {eid}: two consecutive pins share neither a part nor a net",
                )
                complete = False
                continue
            path = model.net(net).shortest_path(ta, tb)
            if path is None:
                ctx.unknown(f"{rule_id}:unrouted", f"hot loop {eid}: a hop has no copper path")
                complete = False
                continue
            paths.append(path)
        out.append(
            LoopCopper(eid, kind, terms[0][0].fp, tuple(paths), complete, model.pad(terms[0][0]).center)
        )
    return out, entries
