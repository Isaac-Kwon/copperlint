"""ESD-RETURN: the ground return of a protection part is short and direct.

A protection part sends the ESD current to ground through its ground pad; the inductance of that path adds
to the clamping voltage the protected part sees. Three checks per protection part that sits on a net of a
connector (facts ``connectors``) and has a ground pad:

* ``via``: the nearest via of the ground net (or a plated through-hole pin of it) is farther from the ground
  pad centre than ``max_via_mm``;
* ``count``: fewer than ``min_vias`` ground vias (or through-hole ground pins) lie within ``via_search_mm`` of
  the pad;
* ``shield``: the ground pad is farther than ``max_ground_mm`` from the nearest ground or shield pad of the
  connector the line comes from.

A ground net with no via at all is listed as unknown (the pad may sit on a same-layer pour; the rule cannot
tell that from a missing return). Distances are straight pad-centre distances, integer nanometres. Vias do
not move with a placement move, so ``delta_cost`` is zero.

Source of the check: the TI ESD layout guide (SLVA680A) calls the inductance between the protection part and
ground critical, wants the part near the connector and a short path to the connector ground or shield; the
via distance and count are heuristics (secondary guides ask for at least two ground vias per array).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.copper import CopperModel, PadRef
from copperlint.copper.kernels import Pt, idist
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, KeyKind, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _esd_lines as lines
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._soft_common import net_pad_index
from copperlint.rules.params import net_key, part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "ESD-RETURN"
_KEYS: Final[frozenset[KeyKind]] = frozenset({"net", "part", "pin"})

PARAMS: Mapping[str, Param] = {
    "max_via_mm": Param(
        1.0,
        "mm",
        "heuristic: nearest ground via within 1 mm of the ground pad centre (TI SLVA680A: minimise the "
        "inductance between the protection part and ground; no number given)",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_vias": Param(
        2,
        "count",
        "heuristic: two ground vias per protection part (secondary layout guides: at least two per array)",
        minimum=1,
        keys=_KEYS,
        stricter="higher",
    ),
    "via_search_mm": Param(
        2.0,
        "mm",
        "heuristic: radius around the ground pad in which a via counts toward min_vias",
        minimum=0.0,
    ),
    "max_ground_mm": Param(
        10.0,
        "mm",
        "heuristic: ground pad of the protection part within 10 mm of the connector's ground or shield pad "
        "(TI SLVA680A: near the connector and a chassis connection near the part; no number given)",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


POUR_RING_NM: Final = mm_to_nm(0.8)
"""A ground pad is on a pour when a ring this far beyond the pad edge lies mostly in poured copper of its net
(past the clearance of a thermal relief)."""


def _on_pour(cm: CopperModel, ref: PadRef, net: str) -> bool:
    """The pad is surrounded by a filled, non-hatched zone piece of its own net on one of its layers."""
    ring: list[Pt] = cm.contact_ring(ref, POUR_RING_NM)
    samples: list[Pt] = [*ring]
    samples += [
        ((ring[i][0] + ring[(i + 1) % len(ring)][0]) // 2, (ring[i][1] + ring[(i + 1) % len(ring)][1]) // 2)
        for i in range(len(ring))
    ]
    for layer in cm.pad(ref).layers:
        for isl in cm.islands_on(layer):
            if isl.net != net or isl.hatched:
                continue
            if sum(1 for q in samples if isl.ring.contains(q) >= 0) * 2 > len(samples):
                return True
    return False


@dataclass(frozen=True, slots=True)
class _Finding:
    check: str
    part: str
    pad: str
    net: str
    at: tuple[int, int]
    measured: int
    limit: Limit
    limit_nm: int
    extra: Mapping[str, Any]


def _analyse(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> tuple[list[_Finding], int] | None:
    outer = ctx
    ctx = with_overrides(ctx, static, intent, PARAMS)
    sc = lines.scope(static, intent, ctx)
    if not sc.protection or not sc.connectors:
        outer.not_applicable("the board has no connector with a protection part on a net of it")
        return None
    fps = static.footprints
    cm: CopperModel = (
        ctx.copper if isinstance(ctx.copper, CopperModel) else CopperModel(static, placement, routing)
    )
    pads_by_net = net_pad_index(static)
    search = mm_to_nm(float(ctx.param("via_search_mm", PARAMS)))
    findings: list[_Finding] = []
    judged = 0
    noted: set[str] = set()
    for row in sc.protection:
        fp = fps[row]
        nets = {p.net for p in fp.pads if p.net is not None and sc.kind(p.net) not in lines.NON_SIGNAL}
        conns = sorted(
            {c[0] for n in nets for c in pads_by_net.get(n, []) if c[0] in sc.connectors and c[0] != row}
        )
        if not conns:
            continue  # not on a connector line
        # a part may tie several pads to one ground net (an array): the pad with the nearest return decides
        best: dict[str, tuple[tuple[int, int], int, list[int], bool]] = {}
        for pi, pad in enumerate(fp.pads):
            if pad.net is None or sc.kind(pad.net) != "ground":
                continue
            ref = PadRef(row, pi)
            centre = cm.pad(ref).center
            gnd = pad.net
            tht = [
                idist(centre, cm.pad(PadRef(*c)).center)
                for c in pads_by_net.get(gnd, [])
                if fps[c[0]].pads[c[1]].kind == PadKind.THT
            ]
            near = sorted([idist(centre, cm.routing.vias[i].at) for i in cm.net_vias(gnd)] + tht)
            on_pour = _on_pour(cm, ref, gnd)
            rank = (0, 0) if on_pour else (1, near[0]) if near else (2, 0)
            if gnd not in best or rank < best[gnd][0]:
                best[gnd] = (rank, pi, near, on_pour)
        for gnd in sorted(best):
            _, pi, near, on_pour = best[gnd]
            pad = fp.pads[pi]
            ref = PadRef(row, pi)
            centre = cm.pad(ref).center
            keys = [pin_key(fp, pi), part_key(fp), net_key(gnd)]
            if not near and not on_pour:
                if gnd not in noted:
                    noted.add(gnd)
                    outer.unknown(
                        f"{RULE_ID}:no_via",
                        f"ground net {gnd} has no via or through-hole pin: the return of {fp.ref} is not "
                        "judged",
                        (fp.ref,),
                    )
                continue
            at = (int(centre[0]), int(centre[1]))
            lim_d = ctx.limit_for("max_via_mm", PARAMS, keys)
            lim_n = ctx.limit_for("min_vias", PARAMS, keys)
            judged += 2
            limit_d = mm_to_nm(float(lim_d.value))
            if on_pour:
                pass  # directly on a pour of the ground net: no via needed beside the pad
            elif near[0] > limit_d:
                findings.append(
                    _Finding(
                        "via", fp.ref, pad.number, gnd, at, near[0], lim_d, limit_d,
                        {"nearest_mm": nm_to_mm(near[0]), "pad": pad.number},
                    )
                )  # fmt: skip
            count = sum(1 for d in near if d <= search)
            need = int(lim_n.value)
            if count < need and not on_pour:
                findings.append(
                    _Finding(
                        "count", fp.ref, pad.number, gnd, at, count, lim_n, need,
                        {"found": count, "needed": need, "search_mm": nm_to_mm(search), "pad": pad.number},
                    )
                )  # fmt: skip
            # shield: the nearest ground / shield pad of a connector of the line
            gpads: list[tuple[int, str]] = []
            for k in conns:
                for kj, kp in enumerate(fps[k].pads):
                    if kp.net is not None and sc.kind(kp.net) == "ground":
                        gpads.append((idist(centre, cm.pad(PadRef(k, kj)).center), fps[k].ref))
            if gpads:
                judged += 1
                lim_g = ctx.limit_for("max_ground_mm", PARAMS, keys)
                limit_g = mm_to_nm(float(lim_g.value))
                d, kref = min(gpads)
                if d > limit_g:
                    findings.append(
                        _Finding(
                            "shield", fp.ref, pad.number, gnd, at, d, lim_g, limit_g,
                            {"connector": kref, "pad": pad.number},
                        )
                    )  # fmt: skip
    findings.sort(key=lambda f: (f.part, f.pad, f.check))
    return findings, judged


class EsdReturn(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"vias"})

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
        for f in found[0]:
            fp = next(x for x in static.footprints if x.ref == f.part)
            count = f.check == "count"
            ratio = (
                (f.limit_nm - f.measured) / f.limit_nm
                if count
                else (f.measured - f.limit_nm) / max(f.limit_nm, 1)
            )
            out.append(
                Violation(
                    RULE_ID,
                    (fp.key,),
                    (fp.ref,),
                    f"{f.pad}|{f.net}|{f.check}",
                    f.measured,
                    f.limit_nm,
                    "count" if count else "mm",
                    f.at,
                    cost=1.0 + ratio,
                    nets=(f.net,),
                    pins=(f"{fp.ref}.{f.pad}",),
                    extra={"check": f.check, "net": f.net, **f.extra},
                    limit_ref=f.limit,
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
        found = _analyse(static, placement, routing, intent, ctx)
        return (0, 0) if found is None else (found[1], len(found[0]))

    def hint(self, v: Violation) -> str:
        x = v.extra
        ref = v.refs[0]
        if x["check"] == "via":
            return (
                f"The ground pad {x['pad']} of {ref} is {x['nearest_mm']:.2f} mm from the nearest "
                f"{x['net']} via (limit {nm_to_mm(v.limit or 0):.2f} mm): put a via next to the pad, "
                f"or into it if the fab allows."
            )
        if x["check"] == "count":
            return (
                f"Only {x['found']} of {x['needed']} {x['net']} vias lie within {x['search_mm']:.1f} mm "
                f"of the ground pad {x['pad']} of {ref}: add ground vias beside the pad."
            )
        return (
            f"The ground pad {x['pad']} of {ref} is {nm_to_mm(v.measured):.1f} mm from the ground of "
            f"{x['connector']} (limit {nm_to_mm(v.limit or 0):.1f} mm): move {ref} toward {x['connector']} "
            f"or tie it to the connector's ground or shield."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if v.extra["check"] == "shield":
            return [FixAction("place_adjacent", {"ref": v.refs[0], "target_ref": str(v.extra["connector"])})]
        return [
            FixAction(
                "add_via",
                {"net": str(v.extra["net"]), "x_mm": nm_to_mm(v.at[0]), "y_mm": nm_to_mm(v.at[1])},
            )
        ]


REGISTRY.register(EsdReturn())
