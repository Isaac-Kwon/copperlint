"""PROX-DECAP-TOPO: how a decoupling capacitor is wired to the pin it serves, and how long its loop is.

Routed boards only. For each decoupling capacitor and the supply pin it serves (an approved ``PROX-DECAP``
intent entry with a target pin, else the nearest power pin of the capacitor's supply within the reach the
facts use for decoupling), two checks:

* ``order``: the supply enters the cap and the pin from the plane or the source at different copper
  distances. Each pad is measured to the nearest entry (a via, or a pad, joined to a plane-sized pour of the
  supply net, else a source pad with pin type power_out), without crossing a plane. The check fires when the
  capacitor is farther from its entry than the pin by more than a tolerance and farther than a shared-via
  allowance: current then reaches the pin before the capacitor. A via at the capacitor pad passes; a via at
  the pin with a track out to the capacitor fires. A via shared by pin and capacitor (a capacitor under a
  ball grid array) passes through the allowance.
* ``loop``: the supply path pin to capacitor plus the ground path capacitor to the nearest ground pad of the
  same part, along copper (through a ground pour by straight crossing), is longer than a limit.

Some vendors recommend the via at the pin, not at the capacitor. That conflict is open, so the rule is on
at the lowest priority class by default; set the priority to off in the intent to silence it. An instance
whose pads do not share copper is skipped and listed as unrouted.

The rule reads copper, which placement moves do not change: ``delta_cost`` is zero and the cost is held at
its start value.
"""

from __future__ import annotations

import heapq
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel, NetGraph, PadRef
from copperlint.copper.kernels import idist
from copperlint.core.geometry import through_board
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.intent.facts import DECAP_REACH_MM
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _prox as px
from copperlint.rules.params import net_key, pair_key, part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PROX-DECAP-TOPO"
PROX_DECAP_ID = "PROX-DECAP"

PARAMS: Mapping[str, Param] = {
    "order_tol_mm": Param(0.3, "mm", "provisional default", minimum=0.0),
    "share_tol_mm": Param(
        0.5,
        "mm",
        "provisional default; accepts a via shared by the pin and a capacitor beneath it",
        minimum=0.0,
    ),
    "max_loop_mm": Param(
        13.0,
        "mm",
        "85th percentile of the supply path from pin to capacitor plus the ground path from capacitor to the "
        "part's nearest ground pad, over 173 decoupling pairs on 14 public boards, 13.04 mm; with the order "
        "check, 34 of 173 pairs fire",
        minimum=0.0,
        keys=frozenset({"pair", "pin", "part", "net"}),
        stricter="lower",
    ),
    "plane_min_area_mm2": Param(
        25.0,
        "mm2",
        "provisional default: a pour of the supply net at least this large counts as a plane",
        minimum=0.0,
    ),
}

Cell = tuple[int, int]


@dataclass(frozen=True, slots=True)
class _Inst:
    cap: Cell
    """Capacitor row and its supply pad."""
    cap_ground: Cell
    pin: Cell
    ground_pads: tuple[Cell, ...]
    """Ground pads of the pin's part."""
    supply: str
    ground: str
    max_loop: int
    """Loop limit (nm) for this instance."""
    loop_ref: Limit
    """Where the loop limit came from."""


@dataclass(frozen=True, slots=True)
class _Measure:
    order: int | None
    """Cap distance to its entry minus pin distance to its entry (nm), None when not measurable."""
    entry_via: str | None
    loop: int | None
    support: int
    """Pin to capacitor supply path length (nm)."""


@dataclass(frozen=True)
class _State(RuleState):
    n: int


def _to_entry(
    g: NetGraph, sources: Sequence[int], entries: frozenset[int], skip: frozenset[int]
) -> tuple[int, int] | None:
    """Shortest copper distance from the source nodes to the nearest entry node, never crossing the areas in
    ``skip``; returns the distance and the entry node. Ties by node id."""
    dist: dict[int, int] = {s: 0 for s in sources}
    heap: list[tuple[int, str, int]] = [(0, g.nid[s], s) for s in sources]
    heapq.heapify(heap)
    done: set[int] = set()
    while heap:
        d, _, u = heapq.heappop(heap)
        if u in done:
            continue
        done.add(u)
        if u in entries:
            return d, u
        for v, w, _e in g.adj[u]:
            nd = d + w
            if v not in done and nd < dist.get(v, 1 << 62):
                dist[v] = nd
                heapq.heappush(heap, (nd, g.nid[v], v))
        pu = (g.nx[u], g.ny[u])
        for a in g.node_areas[u]:
            if a in skip:
                continue
            for v in g.areas[a].members:
                if v == u or v in done:
                    continue
                nd = d + idist(pu, (g.nx[v], g.ny[v]))
                if nd < dist.get(v, 1 << 62):
                    dist[v] = nd
                    heapq.heappush(heap, (nd, g.nid[v], v))
    return None


def _via_id(node_id: str) -> str:
    """``V:<via id>@<layer>`` to the via id."""
    return node_id[2:].rsplit("@", 1)[0]


def _entries(
    copper: CopperModel, g: NetGraph, supply: str, plane_min_nm2: int
) -> tuple[frozenset[int], frozenset[int]]:
    """Entry nodes of a supply net and the area indices of its planes."""
    plane_ids = {i.id for i in g.islands if i.area2 // 2 >= plane_min_nm2}
    skip = frozenset(k for k, a in enumerate(g.areas) if a.kind == "island" and a.id in plane_ids)
    vias: set[str] = set()
    pads: set[PadRef] = set()
    for k in skip:
        for n in g.areas[k].members:
            if g.nid[n].startswith("V:"):
                vias.add(_via_id(g.nid[n]))
            elif n in g.node_pad:
                pads.add(g.node_pad[n])
    nodes: set[int] = {n for n, i in enumerate(g.nid) if i.startswith("V:") and _via_id(i) in vias}
    for ref in pads:
        nodes.update(g.pad_nodes.get(ref, ()))
    if not nodes:
        for ref in g.pads:
            pad = copper.static.footprints[ref.fp].pads[ref.pad]
            if pad.pintype == "power_out":
                nodes.update(g.pad_nodes.get(ref, ()))
    return frozenset(nodes), skip


def _measure(copper: CopperModel, inst: _Inst, plane_min_nm2: int) -> _Measure | None:
    gs = copper.net(inst.supply)
    gg = copper.net(inst.ground)
    p, c = PadRef(*inst.pin), PadRef(*inst.cap)
    cg = PadRef(*inst.cap_ground)
    if not gs.connected(p, c):
        return None
    ground_pads = [PadRef(*g) for g in inst.ground_pads]
    loop_g = gg.pad_distance(cg, ground_pads) if ground_pads else None
    support = gs.pad_distance(p, c)
    if support is None or loop_g is None:
        return None
    entries, skip = _entries(copper, gs, inst.supply, plane_min_nm2)
    order: int | None = None
    via: str | None = None
    if entries:
        dp = _to_entry(gs, gs.nodes_of(p), entries, skip)
        dc = _to_entry(gs, gs.nodes_of(c), entries, skip)
        if dp is not None and dc is not None:
            order = dc[0] - dp[0]
            node = dp[1]
            nid = gs.nid[node]
            via = _via_id(nid) if nid.startswith("V:") else None
    return _Measure(order, via, support + loop_g, support)


def _instances(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> list[_Inst]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    fps = static.footprints
    resolver = px.Resolver(static, intent)
    facts = ctx.facts
    out: list[_Inst] = []
    fixed_caps: set[int] = set()

    def ground_of(row: int, supply: str) -> tuple[str, int] | None:
        for i, pad in enumerate(fps[row].pads):
            if pad.net is not None and pad.net != supply:
                kinds = {str(n["name"]): str(n["kind"]) for n in px.as_list(facts.get("nets"))}
                if kinds.get(pad.net) == "ground":
                    return pad.net, i
        return None

    def ground_pads(row: int, net: str) -> tuple[Cell, ...]:
        return tuple((row, i) for i in px.pads_on_net(fps[row], net))

    def loop_limit(cap: Cell, pin: Cell, supply: str) -> tuple[int, Limit]:
        c_fp, i_fp = fps[cap[0]], fps[pin[0]]
        i_pin = pin_key(i_fp, pin[1])
        keys: tuple[InstanceKey, ...] = (
            pair_key(part_key(c_fp), i_pin),
            pair_key(part_key(c_fp), part_key(i_fp)),
            i_pin,
            part_key(c_fp),
            net_key(supply),
        )
        ref = ctx.limit_for("max_loop_mm", PARAMS, keys)
        return mm_to_nm(float(ref.value)), ref

    for entry in px.approved_entries(intent, PROX_DECAP_ID):
        target = entry.get("target")
        cap_row = resolver.row_of_token(str(entry.get("component", "")))
        if cap_row is None or not isinstance(target, Mapping) or target.get("pin") is None:  # pyright: ignore[reportUnknownMemberType]
            continue
        t_row = resolver.row_of_token(str(target.get("ref", "")))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        pin = px.pad_by_token(fps[t_row], str(target["pin"])) if t_row is not None else None  # pyright: ignore[reportUnknownArgumentType]
        if t_row is None or pin is None or fps[t_row].pads[pin].net is None or cap_row in fixed_caps:
            continue
        supply = str(fps[t_row].pads[pin].net)
        c_pads = px.pads_on_net(fps[cap_row], supply)
        g = ground_of(cap_row, supply)
        if not c_pads or g is None:
            continue
        fixed_caps.add(cap_row)
        limit, ref = loop_limit((cap_row, c_pads[0]), (t_row, pin), supply)
        out.append(
            _Inst(
                (cap_row, c_pads[0]),
                (cap_row, g[1]),
                (t_row, pin),
                ground_pads(t_row, g[0]),
                supply,
                g[0],
                limit,
                ref,
            )
        )

    reach = mm_to_nm(DECAP_REACH_MM)
    thickness = static.stackup.board_thickness
    poses = px.Poses.of(placement)
    for cand in px.as_list(facts.get("decap_candidates")):
        if cand.get("class") != "decap":
            continue
        cap_row = resolver.row_of_id(str(cand["component"]["id"]))
        if cap_row is None or cap_row in fixed_caps:
            continue
        supply, ground = str(cand["nets"][0]), str(cand["nets"][1])
        c_pads = px.pads_on_net(fps[cap_row], supply)
        g_pads = px.pads_on_net(fps[cap_row], ground)
        if not c_pads or not g_pads:
            continue
        cp = poses.at(cap_row)
        cc = px.pad_centre(fps[cap_row], c_pads[0], cp)
        best: tuple[int, int, int] | None = None
        for pin in px.as_list(cand.get("pins")):
            row = resolver.row_of_id(str(pin["id"]))
            pad = px.pad_by_number(fps[row], str(pin["pad"])) if row is not None else None
            if row is None or pad is None:
                continue
            pp = poses.at(row)
            d = through_board(cc, cp[3], px.pad_centre(fps[row], pad, pp), pp[3], thickness)
            if d <= reach and (best is None or (d, row, pad) < best):
                best = (d, row, pad)
        if best is None:
            continue
        _, row, pad = best
        gp = tuple((row, i) for i in px.pads_on_net(fps[row], ground))
        limit, ref = loop_limit((cap_row, c_pads[0]), (row, pad), supply)
        out.append(
            _Inst((cap_row, c_pads[0]), (cap_row, g_pads[0]), (row, pad), gp, supply, ground, limit, ref)
        )
    out.sort(key=lambda i: (fps[i.cap[0]].key, i.cap[1], fps[i.pin[0]].key, i.pin[1]))
    return out


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> list[tuple[_Inst, _Measure]]:
    copper = ctx.copper if isinstance(ctx.copper, CopperModel) else CopperModel(static, placement, routing)
    plane_min = round(float(ctx.param("plane_min_area_mm2", PARAMS)) * 1_000_000 * 1_000_000)
    found: list[tuple[_Inst, _Measure]] = []
    for inst in _instances(static, placement, intent, ctx):
        m = _measure(copper, inst, plane_min)
        fps = static.footprints
        if m is None:
            ic = fps[inst.pin[0]]
            ctx.unknown(
                f"{RULE_ID}:unrouted",
                f"{fps[inst.cap[0]].ref} and {ic.ref} pin {ic.pads[inst.pin[1]].number} "
                f"do not share copper on {inst.supply} / {inst.ground}",
                (fps[inst.cap[0]].ref, fps[inst.pin[0]].ref),
            )
            continue
        found.append((inst, m))
    return found


def _violations(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> tuple[list[Violation], int]:
    fps = static.footprints
    ctx = with_overrides(ctx, static, intent, PARAMS)
    order_ref = ctx.limit_for("order_tol_mm", PARAMS)
    order_tol = mm_to_nm(float(order_ref.value))
    share_tol = mm_to_nm(float(ctx.param("share_tol_mm", PARAMS)))
    poses = px.Poses.of(placement)
    measured = _evaluate(static, placement, routing, intent, ctx)
    out: list[Violation] = []
    for inst, m in measured:
        cap_fp, ic_fp = fps[inst.cap[0]], fps[inst.pin[0]]
        cap_pad, ic_pad = cap_fp.pads[inst.cap[1]], ic_fp.pads[inst.pin[1]]
        cap_pose = poses.at(inst.cap[0])
        at = px.pad_centre(cap_fp, inst.cap[1], cap_pose)
        side = px.pair_side(cap_pose[3], poses.side[inst.pin[0]])
        base = f"{inst.supply}|{ic_pad.number}|{cap_pad.number}"
        pins = (px.pin_token(cap_fp, inst.cap[1]), px.pin_token(ic_fp, inst.pin[1]))
        extra: dict[str, Any] = {
            "cap": cap_fp.ref,
            "cap_pad": cap_pad.number,
            "ic": ic_fp.ref,
            "pin": ic_pad.number,
            "net": inst.supply,
        }
        if m.order is not None and m.order > order_tol and m.order > share_tol:
            ex = dict(extra, behind_mm=m.order / 1_000_000)
            if m.entry_via is not None:
                ex["via"] = m.entry_via
            out.append(
                Violation(
                    RULE_ID,
                    (cap_fp.key, ic_fp.key),
                    (cap_fp.ref, ic_fp.ref),
                    f"{base}|order",
                    m.order,
                    order_tol,
                    "mm",
                    at,
                    cost=m.order / order_tol,
                    side=side,
                    nets=(inst.supply,),
                    pins=pins,
                    extra=ex,
                    limit_ref=order_ref,
                )
            )
        limit = inst.max_loop
        if m.loop is not None and m.loop > limit:
            out.append(
                Violation(
                    RULE_ID,
                    (cap_fp.key, ic_fp.key),
                    (cap_fp.ref, ic_fp.ref),
                    f"{base}|loop",
                    m.loop,
                    limit,
                    "mm",
                    at,
                    cost=(m.loop - limit) / max(limit, 1),
                    side=side,
                    nets=(inst.supply, inst.ground),
                    pins=pins,
                    extra=dict(extra, ground=inst.ground),
                    limit_ref=inst.loop_ref,
                )
            )
    return out, len(measured)


class ProxDecapTopo:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks"})
    holds_routing = True  # loop and order follow the copper, which a placement move leaves in place

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        if not px.as_list(ctx.facts.get("decap_candidates")) and not px.approved_entries(
            intent, PROX_DECAP_ID
        ):
            ctx.not_applicable("no decoupling capacitors found")
            return []
        return _violations(static, placement, routing, intent, ctx)[0]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the (capacitor, pin) pairs whose copper could be measured."""
        _, checked = _violations(static, placement, routing, intent, ctx)
        fired = {v.discriminator.rsplit("|", 1)[0] for v in violations}
        return checked, len(fired)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return _State(0)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Zero: the rule measures copper, which a placement move does not change."""
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state

    def hint(self, v: Violation) -> str:
        e = v.extra
        cap, ic, pin, net = e.get("cap"), e.get("ic"), e.get("pin"), e.get("net")
        if v.discriminator.endswith("|order"):
            behind = e.get("behind_mm", 0.0)
            return (
                f"{cap} is behind {ic} pin {pin}: {net} reaches the pin first ({behind:.1f} mm closer than "
                f"the capacitor). Put the via at {cap} pad {e.get('cap_pad')} and run {cap} to the pin."
            )
        limit = (v.limit or 0) / 1_000_000
        length = v.measured / 1_000_000
        return f"Decap loop {cap} to {ic} pin {pin} is {length:.1f} mm of copper (limit {limit:.1f})."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        cap, ic, pin = str(e.get("cap")), str(e.get("ic")), str(e.get("pin"))
        out: list[FixAction] = []
        if v.discriminator.endswith("|order") and "via" in e:
            out.append(
                FixAction(
                    "move_via",
                    {
                        "uuid": str(e["via"]),
                        "net": str(e.get("net")),
                        "target_ref": cap,
                        "target_pin": str(e.get("cap_pad")),
                    },
                )
            )
        out.append(px.place_adjacent(cap, ic, pin))
        return out


REGISTRY.register(ProxDecapTopo())
