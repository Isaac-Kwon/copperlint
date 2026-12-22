"""The nets whose length some entry of the approved design intent owns. Pure; no I/O.

One definition for the rules that must not judge a net's length a second time (ROUTE-DETOUR,
MEANDER-UNMATCHED): a net is owned when a differential pair, a matched group with a length, skew or delay
limit, a clock that is matched or limited, a net class with a length, delay or skew field, or a CON-NET-LEN
entry (the ``net`` form, or the pin form through the net of its pins) names it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _con
from copperlint.rules.builtin._clock import read_clocks
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._mixed import expand_nets, quiet
from copperlint.rules.builtin._prox import as_list

LENGTH_FIELDS = ("length", "delay", "skew")


def has_limit(entry: Mapping[str, Any]) -> bool:
    """Whether an entry states a length, delay or skew field with a value."""
    return any(v is not None and any(w in str(k) for w in LENGTH_FIELDS) for k, v in entry.items())


def _names(static: BoardStatic, item: object) -> list[str]:
    """Net names of one token: a net name, a ``a+b`` pair or a glob pattern."""
    text = str(item)
    if text in static.net_index:
        return [text]
    return expand_nets(static, text.split("+") if "+" in text and "*" not in text else [text])


def length_owned_nets(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    rule_id: str,
    *,
    all_groups: bool = False,
) -> set[str]:
    """Names of the nets a length, skew or delay entry owns. ``all_groups`` also counts a matched group that
    states no limit (MEANDER-UNMATCHED's long-standing reading)."""
    out: set[str] = set()
    for e in approved(intent, "diff_pairs"):
        out.update(_names(static, e.get("p")))
        out.update(_names(static, e.get("n")))
    for e in approved(intent, "matched_groups"):
        if all_groups or has_limit(e):
            for item in as_list(e.get("nets")):
                out.update(_names(static, item))
    for e in approved(intent, "net_classes"):
        if has_limit(as_map(e)):
            for item in as_list(e.get("nets")):
                out.update(_names(static, item))
    for e in approved(intent, "constraints"):
        if e.get("kind") != "CON-NET-LEN":
            continue
        if e.get("net") is not None:
            out.update(_names(static, e.get("net")))
        for key in ("from", "to"):
            if e.get(key) is None:
                continue
            try:
                row, pads, _ = _con.endpoint(static, intent, e.get(key), key)
            except _con.FieldError:  # an unresolved pin is CON-NET-LEN's to report
                continue
            fp = static.footprints[row]
            for i in pads if pads is not None else range(len(fp.pads)):
                if (net := fp.pads[i].net) is not None:
                    out.add(net)
    owning = {str(e.get("id")) for e in approved(intent, "clocks") if e.get("matched") or has_limit(e)}
    if owning:
        for clk in read_clocks(static, intent, quiet(ctx), rule_id):
            if clk.id in owning:
                for r in (*clk.sources, *clk.loads):
                    n = static.footprints[r.fp].pads[r.pad].net
                    if n is not None:
                        out.add(n)
    return out
