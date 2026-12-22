"""RET-VIA: a fast signal changes layer without a return (ground) via beside it.

Scope nets are the classified fast nets plus nets an approved ``net_signals`` record gives an edge of at
most ``scope_max_rise_ps``. A signal via on a scope net (a via where the net's copper reaches two or more
copper layers) moves the signal from the reference plane next to its upper layer to the one next to its
lower layer. The return current has to follow, through a via of the reference nets (or a ground
net) that connects the planes:

* ``ref_net_change``: the two ends are referenced to planes of different nets (for example GND and a supply);
* ``ref_layer_change``: same reference net, different plane layers.

When the two ends share a qualifying reference layer the return can stay on it and the via is not judged
(param ``common_reference``). The check counts return vias (and plated through-hole pins) of a reference or
ground net whose span covers the reference layers, within ``max_return_via_mm`` centre to centre; fewer than
``min_return_vias`` fires. Placement moves do not move copper: ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Final

from copperlint.copper import CopperModel
from copperlint.copper.kernels import Pt, idist
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._signal import SCOPE_MAX_RISE_PARAM, record_scope
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "RET-VIA"
NEAR_REF_NM: Final = mm_to_nm(5.0)
"""How far from a via a plane island still counts as the reference of that spot."""

PARAMS: Mapping[str, Param] = {
    "max_return_via_mm": Param(
        5.08,
        "mm",
        "TI SPRAAR7J 2.4: stitching vias within 200 mils (center-to-center, closer is better) of the signal "
        "transition vias; tighter vendor values are per-net limits: AMD UG863 one ground via within 50 mil "
        "(1.27 mm), TI SNLA426 within 50 mils",
        minimum=0.0,
        keys=frozenset({"net"}),
        stricter="lower",
    ),
    "min_return_vias": Param(
        1,
        "count",
        "AMD UG863: any signal layer switching via needs one ground via within the radius",
        minimum=1,
        keys=frozenset({"net"}),
        stricter="higher",
    ),
    "common_reference": Param(
        "exempt",
        "text",
        "heuristic: a via whose two ends share a reference plane layer keeps the return on it and is not "
        "judged; require judges every layer change (the AMD UG863 reading)",
        choices=("exempt", "require"),
    ),
    "min_ref_coverage": Param(
        0.5,
        "ratio",
        "provisional default, as RET-PATH: a layer is a reference if its plane pours cover at least this "
        "share of the board outline area",
        minimum=0.0,
    ),
    "scope": Param(
        "classified",
        "text",
        "provisional default: classified = nets of an approved class of kind high_speed or clock, nets with "
        "a fast-signal name (clock, SPI, converter, USB, Ethernet, MIPI, SD/QSPI, LVDS, HDMI, PCIe, SATA), "
        "and differential pair candidates where one net has a fast name or class; nets the intent marks "
        "as slow analog are skipped unless a class opts them in; all_signals adds every signal net",
        choices=("classified", "all_signals"),
    ),
    "scope_max_rise_ps": SCOPE_MAX_RISE_PARAM,
}


@dataclass(frozen=True, slots=True)
class _Finding:
    net: str
    via: str
    at: Pt
    layers: tuple[str, str]
    kind: str
    ref_nets: tuple[str, ...]
    found: int
    needed: int
    nearest: int
    """Distance to the ``needed``-th nearest eligible return via, or twice the limit when there are fewer."""
    exists: bool
    limit: Limit
    count_limit: Limit


@dataclass(frozen=True, slots=True)
class Case:
    """A judged signal via and the return vias around it (used by the defect generators too)."""

    net: str
    via: int
    """Index into ``routing.vias``."""
    radius: int
    needed: int
    returns: tuple[tuple[int, str, int], ...]
    """``(distance nm, "via" | "pad", index)`` of every eligible return via, nearest first."""


@dataclass(frozen=True, slots=True)
class _Analysis:
    findings: tuple[_Finding, ...]
    judged: int
    cases: tuple[Case, ...] = ()


def _scope(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[str]:
    """Sorted names of the nets the rule judges (``ctx`` with the overrides applied). The one definition: the
    rule's run and the router's prices both read it."""
    plane = rc.plane_nets(ctx, static)
    return sorted(
        {
            *rc.scope_nets(static, intent, ctx, plane, str(ctx.param("scope", PARAMS))),
            *(record_scope(static, intent, ctx, float(ctx.param("scope_max_rise_ps", PARAMS))) - plane),
        }
    )


def judged_nets(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[str]:
    """The nets this rule judges, as its own run picks them: the router prices only these."""
    return _scope(static, intent, ctx)


def _analyse(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> _Analysis | None:
    outer = ctx
    ctx = with_overrides(ctx, static, intent, PARAMS)
    plane = rc.plane_nets(ctx, static)
    scope = _scope(static, intent, ctx)
    if not scope:
        outer.not_applicable("no high-speed, clock or converter signal nets to judge")
        return None
    cm: CopperModel = (
        ctx.copper
        if isinstance(ctx.copper, CopperModel)
        else CopperModel(static, placement, routing, plane_nets=plane)
    )
    if len(cm.layers) < 2:
        outer.not_applicable("single copper layer")
        return None
    kinds = rc.net_kinds(ctx)
    ground = frozenset(n for n, k in kinds.items() if k == "ground")
    min_cov = Fraction(str(float(ctx.param("min_ref_coverage", PARAMS))))
    exempt_common = str(ctx.param("common_reference", PARAMS)) == "exempt"
    findings: list[_Finding] = []
    cases: list[Case] = []
    judged = 0
    no_ref: set[int] = set()
    unfilled: set[int] = set()
    by_net = {n: cm.net_vias(n) for n in cm.net_names}
    for net in scope:
        lim = ctx.limit_for("max_return_via_mm", PARAMS, (net_key(net),))
        cnt = ctx.limit_for("min_return_vias", PARAMS, (net_key(net),))
        radius = mm_to_nm(float(lim.value))
        need = int(cnt.value)
        for vi in by_net.get(net, ()):
            conn = rc.connection_layers(cm, net, vi)
            if len(conn) < 2:
                continue
            lo, hi = conn[0], conn[-1]
            ref_lo, unk_lo = rc.reference_layers(cm, lo, min_cov, plane)
            ref_hi, unk_hi = rc.reference_layers(cm, hi, min_cov, plane)
            for layer, refs, unk in ((lo, ref_lo, unk_lo), (hi, ref_hi, unk_hi)):
                if unk:
                    unfilled.add(layer)
                if not refs:
                    no_ref.add(layer)
            if not ref_lo or not ref_hi:
                continue
            judged += 1
            if exempt_common and set(ref_lo) & set(ref_hi):
                continue
            via = cm.routing.vias[vi]
            ref_layers = sorted(set(ref_lo) | set(ref_hi))
            ref_nets = sorted(
                {n for lay in ref_layers for n in rc.nets_near(cm, lay, via.at, NEAR_REF_NM, plane)} - {net}
            )
            ends = [
                {n for lay in refs for n in rc.nets_near(cm, lay, via.at, NEAR_REF_NM, plane)}
                for refs in (ref_lo, ref_hi)
            ]
            kind = "ref_net_change" if ends[0] != ends[1] else "ref_layer_change"
            eligible = sorted((set(ref_nets) | ground) - {net})
            need_layers = set(range(ref_layers[0], ref_layers[-1] + 1))
            dists: list[tuple[int, str, int]] = []
            for n in eligible:
                for oi in by_net.get(n, ()):
                    other = cm.routing.vias[oi]
                    if need_layers <= set(cm.via_span(other)):
                        dists.append((idist(via.at, other.at), "via", oi))
                for ref in cm.net_pads(n):
                    pc = cm.pad(ref)
                    if pc.kind is PadKind.THT and need_layers <= set(pc.layers):
                        dists.append((idist(via.at, pc.center), "pad", ref.fp * 10_000 + ref.pad))
            dists.sort()
            cases.append(Case(net, vi, radius, need, tuple(dists)))
            within = sum(1 for d, _, _ in dists if d <= radius)
            if within >= need:
                continue
            exists = len(dists) >= need
            nearest = dists[need - 1][0] if exists else 2 * radius
            findings.append(
                _Finding(
                    net,
                    cm.via_id(vi),
                    via.at,
                    (cm.layers[lo], cm.layers[hi]),
                    kind,
                    tuple(ref_nets),
                    within,
                    need,
                    nearest,
                    exists,
                    lim,
                    cnt,
                )
            )
    for layer in sorted(no_ref):
        outer.unknown(
            "RET-VIA:no_reference_layer",
            f"{cm.layers[layer]}: no adjacent layer is a reference plane; its layer changes are not judged",
        )
    for layer in sorted(unfilled):
        outer.unknown(
            "RET-VIA:ref_unknown",
            f"{cm.layers[layer]}: an adjacent plane zone is hatched or has no fill; ask to refill it",
        )
    return _Analysis(tuple(findings), judged, tuple(cases))


def cases(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> tuple[Case, ...]:
    """Every layer-changing signal via that is judged (not exempt), with its eligible return vias."""
    found = _analyse(static, placement, routing, intent, ctx)
    return () if found is None else found.cases


class RetVia(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 2
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks", "vias", "zones"})
    invariants = frozenset({"translation", "rename", "local"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found = _analyse(static, placement, routing, intent, ctx)
        if found is None:
            return []
        out: list[Violation] = []
        for f in found.findings:
            limit = mm_to_nm(float(f.limit.value))
            ratio = (f.nearest - limit) / limit if limit > 0 else 1.0
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    f"{f.net}|{f.via}",
                    f.nearest,
                    limit,
                    "mm",
                    f.at,
                    cost=1.0 + ratio,
                    nets=(f.net,),
                    limit_ref=f.limit,
                    extra={
                        "kind": f.kind,
                        "net": f.net,
                        "via": f.via,
                        "layers": f"{f.layers[0]}-{f.layers[1]}",
                        "ref_nets": ",".join(f.ref_nets),
                        "found": f.found,
                        "needed": f.needed,
                        "exists": f.exists,
                    },
                )
            )
        return out

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances: layer-changing signal vias with judged references; fired: those with a finding."""
        found = _analyse(static, placement, routing, intent, ctx)
        if found is None:
            return 0, 0
        return found.judged, len(found.findings)

    def hint(self, v: Violation) -> str:
        x = v.extra
        net, layers, nets = str(x["net"]), str(x["layers"]), str(x["ref_nets"]) or "ground"
        limit = f"{nm_to_mm(v.limit or 0):.2f}"
        if not x["exists"]:
            where = f"no return via of {nets} reaches the reference planes"
        else:
            where = f"the nearest is {nm_to_mm(v.measured):.2f} mm away"
        why = (
            "the reference planes differ in net, so also stitch them with a capacitor"
            if x["kind"] == "ref_net_change"
            else "the reference plane changes layer"
        )
        return (
            f"{net} changes layer {layers} with {x['found']} of {x['needed']} return via within {limit} mm; "
            f"{where}; {why}: add a via of {nets} beside it."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        nets = str(v.extra.get("ref_nets", "")).split(",")
        net = next((n for n in nets if n), "")
        return [
            FixAction(
                "add_via",
                {
                    "net": net,
                    "x_mm": nm_to_mm(v.at[0]),
                    "y_mm": nm_to_mm(v.at[1]),
                    "uuid": str(v.extra["via"]),
                },
            )
        ]


REGISTRY.register(RetVia())
