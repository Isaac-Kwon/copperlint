"""AN-DIG-UNDER: no digital, clock or switching copper under the body of a converter or a reference.

Subjects are the parts of the intent's ``data_converters`` and ``references`` entries and the
``boundary_components`` of analog ``partitions``. For each subject the rule adds up, per digital net, the
length of track and arc copper that lies inside the part's courtyard on any layer (a via inside the
courtyard counts as its diameter). A net that attaches to the subject's own pads is left out: how a
converter's own digital pins fan out is MS-DIG-AWAY's business, this rule is about foreign digital copper
under the body. Digital nets come from the approved intent (see ``_mixed.net_domains``); nothing is guessed
from net names.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule at
its start value."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel, Ring
from copperlint.core.model import BoardStatic, Footprint, Placement, Polygon, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, InstanceKey, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._extent import cover
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._mixed_copper import length_inside, net_segments, ring_of
from copperlint.rules.builtin._prox import as_list, as_map, fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.params import group_key, net_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "AN-DIG-UNDER"

PARAMS: Mapping[str, Param] = {
    "max_under_mm": Param(
        0.0,
        "mm",
        "(heuristic) zero allowed under the body; ADI AD7654 / AD7170 data sheets, application hints: "
        "'Running digital lines under the device should be avoided because these couple noise onto the die'",
        minimum=0.0,
        keys=frozenset({"part", "net", "group"}),
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class Subject:
    row: int
    keys: tuple[InstanceKey, ...]
    """Entry (most specific), then the part."""
    why: str


def subjects(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[Subject]:
    out: dict[int, Subject] = {}
    for c in mx.read_converters(static, intent, ctx, RULE_ID):
        fp = static.footprints[c.row]
        out.setdefault(
            c.row, Subject(c.row, (group_key(f"data_converters/{c.id}"), part_key(fp)), "converter")
        )
    for r in mx.read_references(static, intent, ctx, RULE_ID):
        fp = static.footprints[r.row]
        out.setdefault(r.row, Subject(r.row, (group_key(f"references/{r.id}"), part_key(fp)), "reference"))
    for e in approved(intent, "partitions"):
        if e.get("kind") != "analog":
            continue
        for tok in as_list(e.get("boundary_components")):
            row = resolve_token(static, intent, str(tok))
            if row is not None:
                out.setdefault(row, Subject(row, (part_key(static.footprints[row]),), "analog boundary part"))
    return [out[r] for r in sorted(out)]


def body_cost(measured: int, limit: int) -> float:
    """Cost of ``measured`` nm of digital copper under a body against the allowance ``limit``."""
    return (measured - limit) / (limit if limit > 1_000_000 else 1_000_000)


def body_polygons(static: BoardStatic, placement: Placement, subject: Subject) -> tuple[Polygon, ...]:
    """The courtyard polygons (else the box around the pads) the subject's body is judged by."""
    return cover(static.footprints[subject.row], poses(placement)[subject.row])


def foreign_digital_nets(fp: Footprint, digital: Iterable[str]) -> tuple[str, ...]:
    """The digital nets measured under part ``fp``: all but the ones on its own pads, in sorted order."""
    own = {p.net for p in fp.pads if p.net is not None}
    return tuple(n for n in sorted(digital) if n not in own)


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    """Findings, subjects checked, (subject, foreign digital net) pairs measured. A digital net that is a pin
    net of the subject itself is not measured (it has to reach the part), so a board whose only digital nets
    are the converter's own has nothing to measure."""
    model: CopperModel = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    domains = mx.net_domains(static, intent, ctx)
    subs = subjects(static, intent, ctx)
    found: list[Violation] = []
    if not subs or not domains.digital:
        return found, len(subs), len(domains.digital)
    foreign = 0
    segs = {n: net_segments(model, n) for n in sorted(domains.digital)}
    for sub in subs:
        fp = static.footprints[sub.row]
        polys = body_polygons(static, placement, sub)
        if not polys:
            ctx.unknown(f"{RULE_ID}:courtyard_missing", f"{fp.ref}: no courtyard and no pads", (fp.ref,))
            continue
        rings: list[Ring] = [ring_of(p) for p in polys]
        for net in foreign_digital_nets(fp, segs):
            ss = segs[net]
            foreign += 1
            total = 0
            first: tuple[int, int] | None = None
            layers: set[int] = set()
            vias: set[tuple[int, int]] = set()
            for s in ss:
                for ring in rings:
                    if not ring.box_hits(*s.box()):
                        continue
                    if s.via:
                        if ring.contains(s.a) < 0:
                            continue
                        layers.add(s.layer)
                        if s.a not in vias:  # a via is one piece of copper on every layer it spans
                            vias.add(s.a)
                            total += s.width
                            first = first or s.a
                        break
                    n, at = length_inside(s.a, s.b, ring)
                    if n > 0:
                        total += n
                        layers.add(s.layer)
                        first = first or at or s.a
                        break
            if total <= 0 or first is None:
                continue
            limit_ref = ctx.limit_for("max_under_mm", PARAMS, (*sub.keys, net_key(net)))
            limit = mm_to_nm(float(limit_ref.value))
            if total <= limit:
                continue
            found.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    net,
                    total,
                    limit,
                    "mm",
                    first,
                    cost=body_cost(total, limit),
                    nets=(net,),
                    extra={"net": net, "part": fp.ref, "subject": sub.why, "layers": sorted(layers)},
                    limit_ref=limit_ref,
                )
            )
    return found, len(subs), foreign


class AnDigUnder(RoutingOnly):
    id = RULE_ID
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
        found, subjects, digital = _evaluate(static, placement, routing, intent, ctx)
        if subjects == 0:
            ctx.not_applicable("no converter, reference or analog boundary part in the intent")
        elif digital == 0:
            ctx.not_applicable(
                "no foreign digital net known: every digital net is a pin net of the part itself; declare "
                "net_classes of kind clock / high_speed or a digital partition for the other digital copper"
            )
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
        """Instances are the subject parts; fired are the subjects with a finding."""
        _, subjects, _ = _evaluate(static, placement, routing, intent, ctx)
        return subjects, len({v.ids for v in violations})

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        return (
            f"{fmt_mm(v.measured)} mm of {e.get('net')} copper runs under {e.get('part')} "
            f"(limit {fmt_mm(v.limit or 0)} mm): reroute it around the body or onto the far side of a "
            f"ground plane."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        return [FixAction("reroute_hint", {"net": str(e.get("net", "")), "avoid": str(e.get("part", ""))})]


REGISTRY.register(AnDigUnder())
