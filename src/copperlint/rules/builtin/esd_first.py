"""ESD-FIRST: a protection device comes first on every line that leaves the board at a connector.

For each connector pad on a signal or power net (ground and chassis nets are skipped) the rule looks at the
parts on that same net. A transient suppressor or ESD array is recognised by library id and value text, or
named in an approved ``ESD-FIRST`` proximity entry. Three checks per connector pad:

* ``order``: another part on the net (not a protection part, not a connector, not a test point, and not a
  fuse, bead or choke on a power net) is reached before the protection part by more than a tolerance;
* ``distance``: the protection part is farther from the connector than a limit (external connectors only);
* ``unprotected``: the net has no protection part at all (off by default; intent-marked external connectors
  only).

Distances follow copper along the net when the net is fully routed, else they are straight pad-centre
distances (through the board for opposite sides). A connector is external when the intent anchors it to an
edge or marks it ``external``, or when the facts call its footprint edge-mounted; other connectors only get
the order check. Only parts that share the connector pad's own net are seen, so a series part that splits
the net (a resistor, a fuse) ends the line for this rule.

Routed instances are report-only: copper does not move with a part, so they are held at their start value
and ``delta_cost`` is zero for them. Placement instances have exact deltas.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel, PadRef
from copperlint.core.geometry import through_board
from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _esd_parts as parts
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._soft_common import fact_components, fact_nets, net_pad_index
from copperlint.rules.params import net_key, pair_key, part_key, pin_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "ESD-FIRST"

_KEYS: frozenset[KeyKind] = frozenset({"pin", "part", "pair", "net"})

PARAMS: Mapping[str, Param] = {
    "mode": Param(
        "auto",
        "choice",
        "provisional default: copper distances when the net is fully routed, else straight distances",
        choices=("auto", "placement", "routed"),
    ),
    "max_dist_mm": Param(
        10.0,
        "mm",
        "provisional default; vendor application notes say to place the device as close to the connector as "
        "possible and give no number",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "order_tol_mm": Param(
        0.5,
        "mm",
        "provisional default",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "check_unprotected": Param(
        False,
        "flag",
        "off by default: a line may be protected by a part on the far side of a series element, which this "
        "rule cannot see; applies to connectors the intent marks external, and, as a per-net or per-pin "
        "value (an interface profile writes it for the lines it binds), to that line on any connector",
        keys=_KEYS,
    ),
    "allowed_before_power": Param(
        "fuse,ferrite,cmc",
        "list",
        "provisional default: a fuse or PTC, a ferrite bead or a common-mode choke may precede the "
        "protection part on a power net",
    ),
}

Cell = tuple[int, int]
"""``(footprint row, pad index)``."""


@dataclass(frozen=True, slots=True)
class _Inst:
    k: Cell
    net: str
    t_pads: tuple[Cell, ...]
    x_pads: tuple[Cell, ...]
    external: bool
    routed: bool
    r_t: tuple[int, Cell] | None
    """Routed distance to the nearest protection pad and that pad."""
    r_x: tuple[int, Cell] | None
    """Routed distance to the nearest other pad and that pad (None: no other part on the line)."""
    rows: frozenset[int]
    max_dist: int
    """Distance limit (nm) to the protection part for this connector pin."""
    order_tol: int
    dist_ref: Limit
    tol_ref: Limit


@dataclass(frozen=True, slots=True)
class _Unprotected:
    k: Cell
    net: str
    limit_ref: Limit | None = None


@dataclass(frozen=True, slots=True)
class _Eval:
    d_t: int
    t: Cell
    d_x: int | None
    x: Cell | None


@dataclass(frozen=True)
class _Model:
    fps: tuple[Footprint, ...]
    thickness: int
    insts: tuple[_Inst, ...]
    unprotected: tuple[_Unprotected, ...]
    row_insts: Mapping[int, tuple[int, ...]]


@dataclass(frozen=True)
class _State(RuleState):
    model: _Model
    poses: px.Poses
    costs: tuple[float, ...]
    weight: float


# --------------------------------------------------------------------------- model


def _build(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> _Model:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    fps = static.footprints
    facts = ctx.facts
    resolver = px.Resolver(static, intent)
    comps = fact_components(facts)
    kinds = fact_nets(facts)
    pads_by_net = net_pad_index(static)
    has_copper = bool(routing.tracks or routing.arcs or routing.zones)
    mode = str(ctx.param("mode", PARAMS))
    allowed = {s.strip() for s in str(ctx.param("allowed_before_power", PARAMS)).split(",") if s.strip()}

    def info(row: int) -> tuple[str, str, str, str]:
        fp = fps[row]
        c = comps.get(fp.key, {})
        return (
            fp.ref,
            str(c.get("lib_id") or fp.lib_id),
            str(c.get("value") or fp.field("Value") or ""),
            str(c.get("role") or "unknown"),
        )

    roles = [info(r)[3] for r in range(len(fps))]
    declared: set[int] = set()
    for entry in px.approved_entries(intent, RULE_ID):
        row = resolver.row_of_token(str(entry.get("component", "")))
        if row is None:
            ctx.unknown("other", f"intent entry {entry.get('id')}: component not found")
        else:
            declared.add(row)
    is_t = [r in declared or parts.is_protection(*info(r)) for r in range(len(fps))]
    series = [parts.series_kind(*info(r)) for r in range(len(fps))]

    marked: set[int] = set()
    for a in approved(intent, "anchors"):
        row = resolver.row_of_token(str(a.get("component", "")))
        if row is not None and (a.get("external") is True or a.get("edge") is not None):
            marked.add(row)
    edge_facts = {
        str(c["component"]["id"]) for c in px.as_list(facts.get("connectors")) if c.get("edge_candidate")
    }
    connector_rows: list[int] = []
    for c in px.as_list(facts.get("connectors")):
        row = resolver.row_of_id(str(c["component"]["id"]))
        if row is None:
            ctx.unknown("other", f"connector {c['component'].get('ref')} not on the board")
        else:
            connector_rows.append(row)
    connector_rows = sorted(set(connector_rows), key=lambda r: fps[r].key)
    if not connector_rows:
        return _Model(fps, static.stackup.board_thickness, (), (), {})

    copper = ctx.copper if isinstance(ctx.copper, CopperModel) else CopperModel(static, placement, routing)
    insts: list[_Inst] = []
    unprotected: list[_Unprotected] = []
    reported_diodes: set[int] = set()
    for krow in connector_rows:
        external = krow in marked or fps[krow].key in edge_facts
        for kpi, kpad in enumerate(fps[krow].pads):
            net = kpad.net
            if net is None:
                continue
            kind = kinds.get(net, {}).get("kind", "signal")
            if kind in ("ground", "no_connect"):
                continue
            cells = pads_by_net.get(net, [])
            t_pads = tuple(c for c in cells if is_t[c[0]] and c[0] != krow)
            x_pads = tuple(
                c
                for c in cells
                if c[0] != krow
                and not is_t[c[0]]
                and roles[c[0]] not in ("connector", "test_point", "mechanical")
                and not (kind == "power" and series[c[0]] in allowed)
            )
            if external:
                for c in cells:
                    r = c[0]
                    if roles[r] == "diode" and not is_t[r] and r not in reported_diodes:
                        reported_diodes.add(r)
                        ctx.unknown(
                            f"{RULE_ID}:unclassified_diode",
                            f"{fps[r].ref} on external line {net} is a diode of no known protection type",
                            (fps[r].ref,),
                        )
            if not t_pads:
                cu = ctx.limit_for(
                    "check_unprotected",
                    PARAMS,
                    [pin_key(fps[krow], kpi), part_key(fps[krow]), net_key(net)],
                )
                # an approved value on this very line (an interface binding) names it an external line
                if bool(cu.value) and (krow in marked or cu.layer == "instance"):
                    unprotected.append(_Unprotected((krow, kpi), net, cu))
                continue
            routed = False
            r_t = r_x = None
            if mode != "placement" and has_copper:
                g = copper.net(net)
                if g.routing_state() == "fully_connected":
                    me = PadRef(krow, kpi)
                    pt = g.shortest_path(me, [PadRef(*c) for c in t_pads])
                    px_ = g.shortest_path(me, [PadRef(*c) for c in x_pads]) if x_pads else None
                    if pt is not None and (px_ is not None or not x_pads):
                        routed = True
                        r_t = (pt.length, (pt.dst.fp, pt.dst.pad))
                        r_x = None if px_ is None else (px_.length, (px_.dst.fp, px_.dst.pad))
                elif mode == "auto":
                    ctx.unknown(
                        f"{RULE_ID}:unrouted",
                        f"net {net} of {fps[krow].ref} is not fully routed; straight distances used",
                        (fps[krow].ref,),
                    )
                if not routed and mode == "routed":
                    continue
            elif mode == "routed":
                continue
            rows = frozenset({krow, *(c[0] for c in t_pads), *(c[0] for c in x_pads)})
            keys: list[InstanceKey] = [pin_key(fps[krow], kpi)]
            t_parts = sorted({c[0] for c in t_pads}, key=lambda r: fps[r].key)
            keys += [pair_key(part_key(fps[krow]), part_key(fps[r])) for r in t_parts]
            keys += [part_key(fps[krow]), *(part_key(fps[r]) for r in t_parts), net_key(net)]
            dist_ref = ctx.limit_for("max_dist_mm", PARAMS, keys)
            tol_ref = ctx.limit_for("order_tol_mm", PARAMS, keys)
            insts.append(
                _Inst(
                    (krow, kpi),
                    net,
                    t_pads,
                    x_pads,
                    external,
                    routed,
                    r_t,
                    r_x,
                    rows,
                    mm_to_nm(float(dist_ref.value)),
                    mm_to_nm(float(tol_ref.value)),
                    dist_ref,
                    tol_ref,
                )
            )

    row_insts: dict[int, list[int]] = {}
    for i, inst in enumerate(insts):
        if not inst.routed:
            for r in sorted(inst.rows):
                row_insts.setdefault(r, []).append(i)
    return _Model(
        fps,
        static.stackup.board_thickness,
        tuple(insts),
        tuple(unprotected),
        {r: tuple(v) for r, v in row_insts.items()},
    )


# --------------------------------------------------------------------------- evaluation


def _nearest(
    model: _Model, k: Cell, cells: Sequence[Cell], pose_of: px.PoseGetter
) -> tuple[int, Cell] | None:
    if not cells:
        return None
    kp = pose_of(k[0])
    kc = px.pad_centre(model.fps[k[0]], k[1], kp)
    best: tuple[int, Cell] | None = None
    for c in cells:
        pp = pose_of(c[0])
        d = through_board(kc, kp[3], px.pad_centre(model.fps[c[0]], c[1], pp), pp[3], model.thickness)
        if best is None or (d, c) < best:
            best = (d, c)
    return best


def _evaluate(model: _Model, inst: _Inst, pose_of: px.PoseGetter) -> _Eval:
    if inst.routed:
        assert inst.r_t is not None
        return _Eval(
            inst.r_t[0],
            inst.r_t[1],
            None if inst.r_x is None else inst.r_x[0],
            None if inst.r_x is None else inst.r_x[1],
        )
    t = _nearest(model, inst.k, inst.t_pads, pose_of)
    assert t is not None
    x = _nearest(model, inst.k, inst.x_pads, pose_of)
    return _Eval(t[0], t[1], None if x is None else x[0], None if x is None else x[1])


def _order_fires(inst: _Inst, e: _Eval) -> bool:
    return e.d_x is not None and e.d_x < e.d_t - inst.order_tol


def _distance_fires(model: _Model, inst: _Inst, e: _Eval) -> bool:
    return inst.external and e.d_t > inst.max_dist


def _order_cost(inst: _Inst, e: _Eval) -> float:
    assert e.d_x is not None
    return 1.0 + (e.d_t - e.d_x) / max(inst.max_dist, 1)


def _distance_cost(inst: _Inst, e: _Eval) -> float:
    return (e.d_t - inst.max_dist) / max(inst.max_dist, 1)


def _inst_cost(model: _Model, inst: _Inst, pose_of: px.PoseGetter) -> float:
    e = _evaluate(model, inst, pose_of)
    parts_: list[float] = []
    if _order_fires(inst, e):
        parts_.append(_order_cost(inst, e))
    if _distance_fires(model, inst, e):
        parts_.append(_distance_cost(inst, e))
    return math.fsum(parts_)


def _disc(model: _Model, k: Cell, net: str, check: str) -> str:
    return f"{model.fps[k[0]].pads[k[1]].number}#{k[1]}|{net}|{check}"


def _violation(
    model: _Model,
    inst: _Inst,
    e: _Eval,
    check: str,
    poses: px.Poses,
) -> Violation:
    fps = model.fps
    k_fp, t_fp = fps[inst.k[0]], fps[e.t[0]]
    k_pin = px.pin_token(k_fp, inst.k[1])
    t_pin = px.pin_token(t_fp, e.t[1])
    at = px.pad_centre(k_fp, inst.k[1], poses.at(inst.k[0]))
    extra: dict[str, Any] = {
        "connector": k_fp.ref,
        "connector_pin": k_fp.pads[inst.k[1]].number,
        "protection": t_fp.ref,
        "net": inst.net,
        "routed": inst.routed,
        "d_t_mm": e.d_t / 1_000_000,
    }
    side = px.pair_side(poses.side[inst.k[0]], poses.side[e.t[0]])
    if check == "order":
        assert e.x is not None and e.d_x is not None
        x_fp = fps[e.x[0]]
        extra.update(first=x_fp.ref, d_first_mm=e.d_x / 1_000_000)
        return Violation(
            RULE_ID,
            (k_fp.key, t_fp.key, x_fp.key),
            (k_fp.ref, t_fp.ref, x_fp.ref),
            _disc(model, inst.k, inst.net, "order"),
            e.d_t - e.d_x,
            inst.order_tol,
            "mm",
            at,
            cost=_order_cost(inst, e),
            side=side,
            nets=(inst.net,),
            pins=(k_pin, t_pin, px.pin_token(x_fp, e.x[1])),
            extra=extra,
            limit_ref=inst.tol_ref,
        )
    return Violation(
        RULE_ID,
        (k_fp.key, t_fp.key),
        (k_fp.ref, t_fp.ref),
        _disc(model, inst.k, inst.net, "distance"),
        e.d_t,
        inst.max_dist,
        "mm",
        at,
        cost=_distance_cost(inst, e),
        side=side,
        nets=(inst.net,),
        pins=(k_pin, t_pin),
        extra=extra,
        limit_ref=inst.dist_ref,
    )


def _all(model: _Model, poses: px.Poses) -> list[Violation]:
    out: list[Violation] = []
    for inst in model.insts:
        e = _evaluate(model, inst, poses.at)
        if _order_fires(inst, e):
            out.append(_violation(model, inst, e, "order", poses))
        if _distance_fires(model, inst, e):
            out.append(_violation(model, inst, e, "distance", poses))
    for u in model.unprotected:
        k_fp = model.fps[u.k[0]]
        out.append(
            Violation(
                RULE_ID,
                (k_fp.key,),
                (k_fp.ref,),
                _disc(model, u.k, u.net, "unprotected"),
                1,
                None,
                "count",
                px.pad_centre(k_fp, u.k[1], poses.at(u.k[0])),
                cost=1.0,
                side="bottom" if poses.side[u.k[0]] else "top",
                nets=(u.net,),
                pins=(px.pin_token(k_fp, u.k[1]),),
                extra={"connector": k_fp.ref, "connector_pin": k_fp.pads[u.k[1]].number, "net": u.net},
                limit_ref=u.limit_ref,
            )
        )
    return out


# --------------------------------------------------------------------------- rule


class EsdFirst:
    id = RULE_ID
    holds_routing = True  # delta_cost holds copper-dependent findings at their start value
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
        if not px.as_list(ctx.facts.get("connectors")):
            ctx.not_applicable("the board has no connectors")
            return []
        model = _build(static, placement, routing, intent, ctx)
        return _all(model, px.Poses.of(placement))

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the connector pads whose net has a protection part, plus the unprotected checks."""
        model = _build(static, placement, routing, intent, ctx)
        fired = {v.discriminator.rsplit("|", 1)[0] for v in violations}
        return len(model.insts) + len(model.unprotected), len(fired)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        model = _build(static, placement, routing, intent, ctx)
        poses = px.Poses.of(placement)
        costs = tuple(_inst_cost(model, i, poses.at) for i in model.insts)
        return _State(model, poses, costs, ctx.weight)

    def _after(self, state: _State, move: Move) -> tuple[px.Poses, dict[int, float]]:
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        poses = state.poses.moved(new)
        hit: set[int] = set()
        for r in move.rows:
            hit.update(state.model.row_insts.get(r, ()))
        return poses, {i: _inst_cost(state.model, state.model.insts[i], poses.at) for i in sorted(hit)}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the weighted cost of the placement instances the moved parts take part in. Routed
        instances are held at their start value: copper does not move with a part."""
        assert isinstance(state, _State)
        _, after = self._after(state, move)
        return Delta(0, 0, state.weight * math.fsum(c - state.costs[i] for i, c in after.items()))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        poses, after = self._after(state, move)
        costs = tuple(after.get(i, c) for i, c in enumerate(state.costs))
        return _State(state.model, poses, costs, state.weight)

    def hint(self, v: Violation) -> str:
        e = v.extra
        how = "of copper" if e.get("routed") else "straight"
        net = e.get("net")
        conn, tvs = e.get("connector"), e.get("protection")
        pin = e.get("connector_pin")
        if v.discriminator.endswith("|unprotected"):
            return f"{conn} pin {pin} (net {net}) has no protection device."
        if v.discriminator.endswith("|order"):
            return (
                f"{net} reaches {e.get('first')} {e.get('d_first_mm', 0.0):.1f} mm from {conn} before the "
                f"protection part {tvs} ({e.get('d_t_mm', 0.0):.1f} mm, {how}). Put {tvs} between {conn} "
                f"and {e.get('first')}."
            )
        limit = (v.limit or 0) / 1_000_000
        return f"{tvs} is {e.get('d_t_mm', 0.0):.1f} mm {how} from {conn} pin {pin} (limit {limit:.1f} mm)."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        if v.discriminator.endswith("|unprotected"):
            return []  # adding a part is a proposal to the human, not an agent action
        tvs, conn, pin = str(e.get("protection")), str(e.get("connector")), str(e.get("connector_pin"))
        out = [px.place_adjacent(tvs, conn, pin)]
        if v.discriminator.endswith("|order"):
            if e.get("routed"):
                out.append(FixAction("reroute_hint", {"net": str(e.get("net"))}))
            else:
                out.append(FixAction("swap", {"ref": tvs, "target_ref": str(e.get("first"))}))
        return out


REGISTRY.register(EsdFirst())
