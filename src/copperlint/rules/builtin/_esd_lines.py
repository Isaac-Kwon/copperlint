"""The protection parts of a board and the connector lines they sit on, shared by ESD-RETURN and ESD-CAP.

A protection part is classified as ESD-FIRST does: by library id and value text (``_esd_parts``), or named by
an approved ``ESD-FIRST`` proximity entry. A *line* is a net with a pad of a facts connector. Pure; reads the
netlist, the facts and the intent only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _esd_parts as parts
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._soft_common import fact_components, fact_nets

NON_SIGNAL = ("ground", "no_connect")


@dataclass(frozen=True, slots=True)
class Scope:
    protection: tuple[int, ...]
    """Rows of protection parts, sorted by footprint key."""
    connectors: tuple[int, ...]
    kinds: Mapping[str, str]
    """Net name to facts kind (``signal``, ``power``, ``ground``, ...)."""

    def kind(self, net: str) -> str:
        return self.kinds.get(net, "signal")


def scope(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> Scope:
    fps = static.footprints
    comps = fact_components(ctx.facts)
    kinds = {n: str(v.get("kind", "signal")) for n, v in fact_nets(ctx.facts).items()}
    resolver = px.Resolver(static, intent)
    declared: set[int] = set()
    for entry in px.approved_entries(intent, "ESD-FIRST"):
        row = resolver.row_of_token(str(entry.get("component", "")))
        if row is not None:
            declared.add(row)
    prot: list[int] = []
    for row, fp in enumerate(fps):
        c = comps.get(fp.key, {})
        lib = str(c.get("lib_id") or fp.lib_id)
        value = str(c.get("value") or fp.field("Value") or "")
        role = str(c.get("role") or "unknown")
        if row in declared or parts.is_protection(fp.ref, lib, value, role):
            prot.append(row)
    conn_rows: set[int] = set()
    for c in px.as_list(ctx.facts.get("connectors")):
        r = resolver.row_of_id(str(c["component"]["id"]))
        if r is not None:
            conn_rows.add(r)
    conns = sorted(conn_rows, key=lambda r: fps[r].key)
    return Scope(tuple(sorted(prot, key=lambda r: fps[r].key)), tuple(conns), kinds)
