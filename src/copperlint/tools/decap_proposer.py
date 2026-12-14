"""Draft ``PROX-DECAP`` targets from the netlist: which IC each decoupling capacitor was fitted for.

PROX-DECAP only judges a capacitor that already sits near a supply pin, so a board placed from scratch gets
no pull from it. A declared target keeps the capacitor known to the decoupling rules wherever it starts. The
IC is the one the netlist or the schematic sheet decides (``rules.builtin._decap_home``); an ambiguous
capacitor gets no entry.
No pin is named: which supply pin a capacitor serves stays the rule's assignment. Pure.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Final

from copperlint.core.model import BoardStatic, Footprint
from copperlint.rules.builtin import _decap_home as dh
from copperlint.rules.builtin import _prox as px

SOURCE: Final = "decap-proposer@1"
_WHY: Final = {
    dh.SOLE_IC: "the only IC on {net}",
    dh.SHEET: "the only IC on {net} on the capacitor's schematic sheet",
}


def propose_decap_targets(
    static: BoardStatic,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any] | None,
    alias: Callable[[Footprint], str],
) -> list[dict[str, Any]]:
    """``proximity_rules`` entries (all ``proposed``), in footprint order. A capacitor that an approved
    ``PROX-DECAP`` entry of ``intent`` already names gets none."""
    current = intent or {}
    resolver = px.Resolver(static, current)
    named = {
        resolver.row_of_token(str(e.get("component", ""))) for e in px.approved_entries(current, dh.PROX_RULE)
    }
    homes, _ambiguous, _notes = dh.derive_homes(static, current, facts, netlist=True)
    out: list[dict[str, Any]] = []
    ids: set[str] = set()
    for home in homes:
        if home.source == dh.DECLARED or home.cap in named:
            continue
        cap, ic = static.footprints[home.cap], static.footprints[home.ic]
        why = _WHY[home.source].format(net=home.net)
        base = "DECAP_" + re.sub(r"[^A-Za-z0-9_-]", "_", cap.ref)
        eid, i = base, 2
        while eid in ids:
            eid, i = f"{base}_{i}", i + 1
        ids.add(eid)
        out.append(
            {
                "id": eid,
                "rule": dh.PROX_RULE,
                "component": alias(cap),
                "target": {"ref": alias(ic)},
                "provenance": {
                    "by": "auto",
                    "source": SOURCE,
                    "evidence": f"netlist: {cap.ref} belongs to {ic.ref}, {why}",
                },
                "status": "proposed",
            }
        )
    return out
