"""DIFF-POLARITY: a differential pair keeps its polarity from end to end.

Two differential pairs joined by series parts (AC coupling capacitors, damping resistors, ferrites) are one
link: the positive net of the first must continue into the positive net of the second. The rule reads the
netlist: for every pair (approved ``diff_pairs`` entry, else the facts' name candidates) it follows the two
nets through two-pad series parts of the R, C, L and FB families to the nets on the far side. When the far
nets are the two nets of another known pair and the positive one leads to the negative one, the link is
crossed.

A deliberate crossing exists: PCIe, SATA, USB3 and many JESD204 / LVDS receivers detect and invert polarity
(the standard allows it for that lane), and a layout crosses a pair to avoid vias. The rule cannot read the
transceiver's capability, so it does not guess: a net that may be inverted carries a per-instance limit
``allow_inversion`` (an interface profile or the planner writes it from the part's data sheet) and is then not
reported. Pairs that meet at a connector, an IC or a common-mode choke are not followed (more than one
element joins the nets); those are listed as nothing, not as clean.

Netlist only: placement moves change nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, KeyKind, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _netlist as nl
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, as_map
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "DIFF-POLARITY"
_KEYS: Final[frozenset[KeyKind]] = frozenset({"net"})
_SERIES: Final = re.compile(r"^(R|C|L|FB)[A-Za-z]*\d", re.IGNORECASE)

PARAMS: Mapping[str, Param] = {
    "allow_inversion": Param(
        False,
        "flag",
        "off by default: a crossed link is reported. Set it on a net (per-instance limit) whose receiver "
        "supports polarity inversion for that lane (PCIe, SATA, USB 3 and many JESD204 / LVDS receivers "
        "do; the part's data sheet says); the rule cannot read the capability",
        keys=_KEYS,
    ),
}


@dataclass(frozen=True, slots=True)
class _Link:
    first: tuple[str, str]
    second: tuple[str, str]
    parts: tuple[int, int]
    """Rows of the series parts on the positive and the negative net."""
    ref: Limit
    """The ``allow_inversion`` limit that was read for the link."""


def _pairs(intent: Mapping[str, Any], ctx: RuleContext) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[frozenset[str]] = set()

    def add(p: str, n: str) -> None:
        if p and n and p != n and frozenset((p, n)) not in seen:
            seen.add(frozenset((p, n)))
            out.append((p, n))

    for e in approved(intent, "diff_pairs"):
        add(str(e.get("p", "")), str(e.get("n", "")))
    for c in as_list(ctx.facts.get("diff_pair_candidates")):
        add(str(as_map(c).get("p", "")), str(as_map(c).get("n", "")))
    return out


def _series(static: BoardStatic) -> dict[str, list[tuple[str, int]]]:
    """Net to ``(net on the other pad, row)`` of every two-pad series part touching it."""
    out: dict[str, list[tuple[str, int]]] = {}
    for row, fp in enumerate(static.footprints):
        if len(fp.pads) != 2 or not _SERIES.match(fp.ref):
            continue
        a, b = fp.pads[0].net, fp.pads[1].net
        if a is None or b is None or a == b:
            continue
        out.setdefault(a, []).append((b, row))
        out.setdefault(b, []).append((a, row))
    return out


def _links(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> tuple[list[_Link], int]:
    pairs = _pairs(intent, ctx)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    role: dict[str, tuple[int, str]] = {}
    for i, (p, n) in enumerate(pairs):
        role.setdefault(p, (i, "p"))
        role.setdefault(n, (i, "n"))
    series = _series(static)
    found: list[_Link] = []
    seen: set[frozenset[int]] = set()
    judged = 0
    for i, (p, n) in enumerate(pairs):
        for u, row_u in sorted(series.get(p, ())):
            for v, row_v in sorted(series.get(n, ())):
                ru, rv = role.get(u), role.get(v)
                if ru is None or rv is None or ru[0] != rv[0] or ru[0] == i or ru[1] == rv[1]:
                    continue
                key = frozenset((i, ru[0]))
                if key in seen:
                    continue
                seen.add(key)
                judged += 1
                if ru[1] == "p":
                    continue  # p to p and n to n: straight
                keys = [net_key(p), net_key(n), net_key(u), net_key(v)]
                limit = ctx.limit_for("allow_inversion", PARAMS, keys)
                if bool(limit.value):
                    continue
                found.append(_Link((p, n), (u, v), (row_u, row_v), limit))
    return found, judged


def _evaluate(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int]:
    links, judged = _links(static, intent, ctx)
    out: list[Violation] = []
    for lk in links:
        fps = sorted((static.footprints[r] for r in lk.parts), key=lambda f: f.key)
        out.append(
            Violation(
                RULE_ID,
                tuple(f.key for f in fps),
                tuple(f.ref for f in fps),
                f"{lk.first[0]}|{lk.first[1]}>{lk.second[0]}|{lk.second[1]}",
                1,
                0,
                "count",
                nl.part_point(placement, lk.parts[0]),
                cost=1.0,
                nets=(*lk.first, *lk.second),
                limit_ref=lk.ref,
                extra={
                    "p": lk.first[0],
                    "n": lk.first[1],
                    "far_p": lk.second[0],
                    "far_n": lk.second[1],
                    "parts": ",".join(f.ref for f in fps),
                },
            )
        )
    return out, judged


class DiffPolarity(nl.NetlistOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found, judged = _evaluate(static, placement, intent, ctx)
        if judged == 0:
            ctx.not_applicable("no two differential pairs are joined by series parts")
        return found

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        _, judged = _evaluate(static, placement, intent, ctx)
        return judged, len(violations)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        return (
            f"Pair {e.get('p')} / {e.get('n')} reaches {e.get('far_n')} / {e.get('far_p')} through "
            f"{e.get('parts')}: positive leads to negative. Swap the pair on one side, or, if the receiver "
            f"inverts polarity, set allow_inversion on the net."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(DiffPolarity())
