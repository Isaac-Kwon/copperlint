"""HIZ-SPACE: a high-impedance net keeps its distance from copper of other potentials.

Surface leakage between two conductors grows as the gap shrinks, and a node that sees megohms or more has
no margin for it. For every net a ``guards`` entry lists as ``guarded`` the rule measures, per copper
layer, the smallest edge-to-edge clearance from the net's copper to the copper of every other net, and
reports each (guarded net, other net, layer) below the limit. Not judged: the entry's own guard net and its
``ignore_nets`` (same potential), the guarded nets of the entry, and the fixed spacing inside one package: two
pads of one part, and a stub of the guarded net that starts on a pad of a part against the other pins of that
same part (GUARD-RING and the part's data sheet decide that).

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule at
its start value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import Ring
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _hiz as hz
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, fmt_mm
from copperlint.rules.params import group_key, net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "HIZ-SPACE"
SECTION = "guards"

_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})

PARAMS: Mapping[str, Param] = {
    "min_clearance_mm": Param(
        0.5,
        "mm",
        "(heuristic) smallest clearance of a high-impedance net to copper of another potential where no "
        "guard sits between; leakage falls with the gap (clean FR-4 surface resistivity is 1e10 to 1e12 ohm "
        "per square, lower with contamination and humidity: a guard rings-versus-traces knowledge-base "
        "article, secondary) and a guard ring is the cure (TI LMC6035/6036 data sheet, section 7.3.1.1, "
        "Printed Circuit Board Layout for High-Impedance Work); no document gives a distance, derive it "
        "from the entry's leakage budget and set min_clearance_mm",
        minimum=0.001,
        keys=_KEYS,
        stricter="higher",
    ),
}


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


def _owners(
    copper: Sequence[hz.Shape], pads: Sequence[tuple[int, Ring]]
) -> list[tuple[frozenset[int], list[hz.Shape]]]:
    """The shapes of one net grouped by owning parts: a pad belongs to its part, a piece of copper to every
    part whose pad of the net it touches (none: it belongs to no part)."""
    groups: dict[frozenset[int], list[hz.Shape]] = {}
    for fp, ring in pads:
        groups.setdefault(frozenset((fp,)), []).append(ring)
    for s in copper:
        groups.setdefault(frozenset(fp for fp, ring in pads if hz.gap(s, ring) == 0), []).append(s)
    return sorted(groups.items(), key=lambda kv: sorted(kv[0]))


def _cost(measured: int, limit: int) -> float:
    return (limit - measured) / limit


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    found: list[Violation] = []
    checked = 0
    entries = approved(intent, SECTION)
    names = model.net_names
    for e in entries:
        eid = str(e.get("id", ""))
        guarded = [str(x) for x in as_list(e.get("guarded"))]
        skip = set(guarded) | {str(x) for x in as_list(e.get("ignore_nets"))}
        if e.get("guard") is not None:
            skip.add(str(e["guard"]))
        for net in guarded:
            if net not in static.net_index:
                ctx.unknown(f"{RULE_ID}:net_missing", f"guards entry {eid}: no net named {net}")
                continue
            keys: list[InstanceKey] = [group_key(f"{SECTION}/{eid}"), net_key(net)]
            lim = ctx.limit_for("min_clearance_mm", PARAMS, keys)
            limit = mm_to_nm(float(lim.value))
            for layer, lname in enumerate(model.layers):
                mine_all = hz.net_shapes(model, net, layer)
                if not mine_all or not hz.has_track_copper(model, net, layer) and not model.net_islands(net):
                    continue
                mine_copper = list(model.copper_shapes(net, layer))
                mine_pads: list[tuple[int, Ring]] = []
                for ref in model.net_pads(net):
                    pc = model.pad(ref)
                    if layer in pc.layers:
                        mine_pads.append((ref.fp, pc.ring))
                # copper that starts on a pad runs past the neighbouring pins of the same package (the escape
                # stub): the package pitch fixes that spacing, so shapes that belong to one part are not
                # judged against each other (a shape belongs to the parts whose pad of its net it touches)
                mine_groups = _owners(mine_copper, mine_pads)
                box = hz.bbox_of(mine_all)
                assert box is not None
                box = hz.grow(box, limit)
                for other in names:
                    if other in skip:
                        continue
                    o_copper = list(model.copper_shapes(other, layer, box))
                    o_pads: list[tuple[int, Ring]] = []
                    for ref in model.net_pads(other):
                        pc = model.pad(ref)
                        if layer in pc.layers and pc.ring.box_hits(*box):
                            o_pads.append((ref.fp, pc.ring))
                    if not o_copper and not o_pads:
                        continue
                    checked += 1
                    best = None
                    for m_own, m_shapes in mine_groups:
                        for o_own, o_shapes in _owners(o_copper, o_pads):
                            if m_own & o_own:
                                continue
                            cand = hz.min_gap(m_shapes, o_shapes, limit)
                            if cand is not None and (best is None or cand[0] < best[0]):
                                best = cand
                    if best is None:
                        continue
                    fp_row = model.net_pads(net)[0].fp if model.net_pads(net) else 0
                    fpo = static.footprints[fp_row]
                    found.append(
                        Violation(
                            RULE_ID,
                            (fpo.key,),
                            (fpo.ref,),
                            f"{eid}|{net}|{other}|{lname}",
                            best[0],
                            limit,
                            "mm",
                            best[1],
                            cost=_cost(best[0], limit),
                            nets=(net, other),
                            extra={"entry": eid, "net": net, "other": other, "layer": lname},
                            limit_ref=lim,
                        )
                    )
    return found, checked, len(entries)


class HizSpace:
    id = RULE_ID
    holds_routing = True  # delta_cost holds copper-dependent findings at their start value
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found, _, entries = _evaluate(static, placement, routing, intent, ctx)
        if entries == 0:
            ctx.not_applicable("no approved guards entry lists a guarded net")
        return found

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return _Empty()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Zero: a placement move does not move copper, so the cost stays at its start value."""
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the (guarded net, layer, other net) triples with copper of both near each other."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{e.get('net')} is {fmt_mm(v.measured)} mm from {e.get('other')} on {e.get('layer')} "
            f"(limit {fmt_mm(v.limit or 0)} mm); move the copper apart or put a guard between."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": "clearance"})]


REGISTRY.register(HizSpace())
