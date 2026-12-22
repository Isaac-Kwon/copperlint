"""Which nets carry fast edges: the scope shared by STUB and HS-BEND. Pure; the module name starts with an
underscore, so the rule loader does not import it."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._signal import record_scope

# Names of nets that carry fast edges: clocks, USB, Ethernet, MIPI, SD / QSPI, LVDS. Provisional.
_HS_NAME = re.compile(
    r"(?:^|[/_.\-])(?:\w*CLK\w*|SCK|SCLK|MCLK|BCLK|XTAL\d?|USB_?D[PM+\-]?|D[PM]|ETH\w*|RMII\w*|RGMII\w*|MDI\w*"
    r"|MIPI\w*|CSI\w*|DSI\w*|SDIO\w*|QSPI\w*|LVDS\w*|TMDS\w*|HDMI\w*|PCIE\w*|SATA\w*)(?:[_.\-]|\d|$)",
    re.IGNORECASE,
)
_HS_CLASSES = frozenset({"high_speed", "clock"})


def hs_scope(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, max_rise_ps: float
) -> list[str]:
    """Scope nets, sorted: signal nets with a fast-signal name, facts diff-pair candidates, the nets of
    approved intent classes of kind high_speed or clock (and approved intent pairs), and the nets an approved
    ``net_signals`` record gives an edge of at most ``max_rise_ps``."""
    names = {n.name for n in static.nets}
    kinds = {str(n.get("name")): str(n.get("kind")) for n in as_list(ctx.facts.get("nets"))}
    chosen = {n for n in names if _HS_NAME.search(n)}
    for cand in as_list(ctx.facts.get("diff_pair_candidates")):
        c = as_map(cand)
        chosen.update(x for x in (str(c.get("p")), str(c.get("n"))) if x in names)
    for entry in approved(intent, "net_classes"):
        if entry.get("kind") in _HS_CLASSES:
            chosen.update(str(x) for x in as_list(entry.get("nets")) if str(x) in names)
    for entry in approved(intent, "diff_pairs"):
        chosen.update(x for x in (str(entry.get("p")), str(entry.get("n"))) if x in names)
    chosen |= record_scope(static, intent, ctx, max_rise_ps)
    return sorted(n for n in chosen if kinds.get(n, "signal") == "signal")
