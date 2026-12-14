"""CURRENT-WIDTH: tracks narrower than the current they carry needs (IPC-2221, or a supplied IPC-2152 table).

Currents are never guessed. They come from the approved intent:

* ``current_paths``: the current flows between two pins, over the widest route between them;
* ``net_classes`` with ``source`` and ``loads``: each load's current flows from the source pin to the load pin
  over the widest route (currents of loads sharing copper add up);
* ``net_classes`` with ``max_current_a``: the current flows between every pair of terminals of the net
  (connector, inductor, diode and transistor pads, IC power pins), over the widest route of each pair, so a
  small branch to a decoupling capacitor is not on any route.

A piece of copper on several routes carries the larger of the summed precise currents and the coarse one.
Only tracks and arcs are judged; vias, pours and the neck where a track meets a narrower pad are not.
Parallel tracks between the same two points are not summed: the widest route is judged alone.

Routing-only rule: placement moves do not move copper, so ``delta_cost`` returns no change and the placer
holds this rule at its starting value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from fractions import Fraction
from typing import Any, cast

from copperlint.copper import CopperModel, CopperPath, PadRef, Step
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin._ipc_width import DEFAULT_TABLE, Ipc2152Table, dec, ipc2221_width_nm
from copperlint.rules.builtin._routed import copper_of, pad_ref_of_pin
from copperlint.rules.builtin._soft_common import approved, fact_components
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

PARAMS: Mapping[str, Param] = {
    "model": Param(
        "ipc2221",
        "none",
        "IPC-2221B section 6.2; ipc2152_table reads curves the owner supplies (none by default)",
        choices=("ipc2221", "ipc2152_table"),
    ),
    "k_external": Param(0.048, "none", "IPC-2221B section 6.2", minimum=0.0),
    "k_internal": Param(0.024, "none", "IPC-2221B section 6.2", minimum=0.0),
    "internal_as_external": Param(
        False,
        "none",
        "IPC-2152: internal and external layers heat alike; always on for the ipc2152_table model",
    ),
    "delta_t_c": Param(
        10.0,
        "none",
        "provisional default: a common design target",
        minimum=0.1,
        keys=frozenset({"net"}),
        stricter="lower",
    ),
    "max_current_a": Param(
        0.0,
        "A",
        "no board-wide value: the current a net must carry, from its net class or a limits entry on the net",
        minimum=0.0,
        keys=frozenset({"net"}),
        stricter="higher",
        board=False,
    ),
    "copper_um_default": Param(
        35.0, "none", "provisional default: 1 oz, used when the stack-up has no thickness", minimum=1.0
    ),
}

TERMINAL_ROLES = frozenset({"connector", "inductor", "diode", "transistor", "fuse", "ferrite", "protection"})
POWER_PINTYPES = frozenset({"power_in", "power_out"})
MAX_TERMINALS = 40
PPM = 1_000_000


@dataclass(frozen=True)
class CurrentWidthState(RuleState):
    """Nothing to track: copper does not move with a placement move."""


@dataclass(slots=True)
class Source:
    """One place a current was given: a current path, or a net of a net class."""

    key: str
    kind: str
    """``current_paths``, ``loads`` or ``max_current_a``."""
    net: str
    pairs: list[tuple[PadRef, PadRef, Decimal]] = field(default_factory=lambda: [])
    """End points and current of each route (a coarse source lists every terminal pair)."""
    cur_ref: Limit | None = None
    """Where the current came from, for a ``max_current_a`` source."""


@dataclass(slots=True)
class _Piece:
    net: str
    layer: int
    width: int
    precise: Decimal = Decimal(0)
    coarse: Decimal = Decimal(0)
    source: str = ""

    @property
    def current(self) -> Decimal:
        return max(self.precise, self.coarse)


def _maps(x: object) -> list[Mapping[str, Any]]:
    if not isinstance(x, list):
        return []
    return [m for m in cast("list[object]", x) if isinstance(m, Mapping)]  # pyright: ignore[reportUnknownVariableType]


PieceKey = tuple[str, str, int, int]
"""A piece of copper: net, item id (track or arc) and the two graph nodes of the edge (a split track has
several edges, each judged with the current that flows through it)."""


def piece_key(net: str, step: Step) -> PieceKey:
    return (net, step.item, min(step.a, step.b), max(step.a, step.b))


def _num(x: object) -> Decimal | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not x > 0:
        return None
    return dec(x)


def _pin(static: BoardStatic, ref: PadRef) -> str:
    fp = static.footprints[ref.fp]
    return f"{fp.ref}.{fp.pads[ref.pad].number}"


def _terminals(
    static: BoardStatic, model: CopperModel, net: str, roles: Mapping[str, Mapping[str, Any]]
) -> list[PadRef]:
    out: list[PadRef] = []
    for ref in model.net_pads(net):
        fp = static.footprints[ref.fp]
        role = str(roles.get(fp.key, {}).get("role", ""))
        pad = fp.pads[ref.pad]
        if role in TERMINAL_ROLES or (role == "ic" and pad.pintype in POWER_PINTYPES):
            out.append(ref)
    return sorted(out, key=lambda r: (static.footprints[r.fp].key, r.pad))


def _sources(
    static: BoardStatic, model: CopperModel, intent: Mapping[str, Any], ctx: RuleContext
) -> list[Source]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    roles = fact_components(ctx.facts)
    out: list[Source] = []
    class_nets: set[str] = set()

    def resolve(token: object, what: str, entry: str) -> PadRef | None:
        ref, why = pad_ref_of_pin(static, intent, str(token))
        if ref is None:
            ctx.unknown("CURRENT-WIDTH:pin_unresolved", f"{entry}: {what}: {why}")
        return ref

    for entry in sorted(approved(intent.get("current_paths")), key=lambda e: str(e.get("id", ""))):
        cur = _num(entry.get("current_a"))
        if cur is None:
            continue
        a, b = (
            resolve(entry.get("from"), "from", str(entry.get("id"))),
            resolve(entry.get("to"), "to", str(entry.get("id"))),
        )
        if a is None or b is None:
            continue
        na, nb = model.pad_net(a), model.pad_net(b)
        if na is None or na != nb:
            ctx.unknown(
                "CURRENT-WIDTH:net_mismatch", f"{entry.get('id')}: the pins are not on one net", (), ()
            )
            continue
        out.append(Source(f"current_paths:{entry.get('id')}", "current_paths", na, [(a, b, cur)]))

    for entry in sorted(approved(intent.get("net_classes")), key=lambda e: str(e.get("id", ""))):
        eid = str(entry.get("id"))
        nets = sorted({str(n) for n in entry.get("nets") or ()})
        src_tok = entry.get("source")
        loads = _maps(entry.get("loads"))
        src = resolve(src_tok, "source", eid) if src_tok is not None and loads else None
        if src is not None:
            net = model.pad_net(src)
            pairs: list[tuple[PadRef, PadRef, Decimal]] = []
            for ld in sorted(loads, key=lambda ld: str(ld.get("pin"))):
                cur = _num(ld.get("current_a"))
                dst = resolve(ld.get("pin"), "load", eid)
                if cur is None or dst is None:
                    continue
                if model.pad_net(dst) != net or net is None:
                    ctx.unknown(
                        "CURRENT-WIDTH:net_mismatch", f"{eid}: load {ld.get('pin')} is not on the source net"
                    )
                    continue
                pairs.append((src, dst, cur))
            if pairs and net is not None:
                out.append(Source(f"net_classes:{eid}:loads", "loads", net, pairs))
        for net in nets:
            class_nets.add(net)
            cur_ref = ctx.limit_for("max_current_a", PARAMS, (net_key(net),))
            cur = _num(cur_ref.value)
            if cur is None:
                continue
            terms = _terminals(static, model, net, roles)
            if len(terms) < 2:
                ctx.unknown("CURRENT-WIDTH:terminals", f"{eid}: net {net} has fewer than two terminal pads")
                continue
            if len(terms) > MAX_TERMINALS:
                ctx.unknown(
                    "CURRENT-WIDTH:terminals",
                    f"{eid}: net {net} has {len(terms)} terminals; first {MAX_TERMINALS} used",
                )
                terms = terms[:MAX_TERMINALS]
            pairs = [(a, b, cur) for i, a in enumerate(terms) for b in terms[i + 1 :]]
            out.append(Source(f"net_classes:{eid}:{net}", "max_current_a", net, pairs, cur_ref))

    # a limits entry may state the current of a net no net class lists
    stated = sorted(
        {
            k.value
            for (rule, name, k), group in (ctx.overrides.table.items() if ctx.overrides else ())
            if rule == ctx.rule_id
            and name == "max_current_a"
            and k.kind == "net"
            and any(not o.stale for o in group)
        }
    )
    for net in stated:
        if net in class_nets or net not in static.net_index:
            continue
        cur_ref = ctx.limit_for("max_current_a", PARAMS, (net_key(net),))
        cur = _num(cur_ref.value)
        terms = _terminals(static, model, net, roles)
        if cur is None or len(terms) < 2:
            if cur is not None:
                ctx.unknown("CURRENT-WIDTH:terminals", f"limits: net {net} has fewer than two terminal pads")
            continue
        terms = terms[:MAX_TERMINALS]
        pairs = [(a, b, cur) for i, a in enumerate(terms) for b in terms[i + 1 :]]
        out.append(Source(f"limits:{net}", "max_current_a", net, pairs, cur_ref))
    return out


def widest_routes(
    model: CopperModel, sources: Sequence[Source], ctx: RuleContext
) -> list[tuple[Source, CopperPath, Decimal]]:
    """The widest route between the two end pads of every pair of every source, in source order, with the
    current it carries. A pair whose end pads copper does not join is left out and listed as an unknown on
    ``ctx`` once per source."""
    routes: list[tuple[Source, CopperPath, Decimal]] = []
    for src in sources:
        graph = model.net(src.net)
        missing = False
        for a, b, cur in src.pairs:
            wp = graph.widest_path(a, b)
            if wp is None:
                missing = True
                continue
            routes.append((src, wp.path, cur))
        if missing:
            ctx.unknown(
                "CURRENT-WIDTH:unrouted",
                f"{src.key}: some end points are not joined by copper on net {src.net}",
                (),
                (),
            )
    return routes


def current_routes(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> tuple[CopperModel, list[tuple[Source, CopperPath, Decimal]]]:
    """The copper model and the routes CURRENT-WIDTH judges, for rules that read the same current paths
    (the currents are CURRENT-WIDTH's: nothing here reads a current of its own). Problems with the current
    sources are CURRENT-WIDTH's to report, so this reads them on a view whose unknowns are dropped."""
    view = replace(ctx, rule_id="CURRENT-WIDTH", unknowns=[])
    model = copper_of(view, static, placement, routing)
    return model, widest_routes(model, _sources(static, model, intent, view), view)


def _thickness_nm(model: CopperModel, layer: int, ctx: RuleContext) -> int:
    if model.copper_thickness_default:
        return mm_to_nm(float(ctx.param("copper_um_default", PARAMS)) / 1000)
    return model.copper_thickness[layer]


@dataclass(frozen=True, slots=True)
class _Run:
    path: CopperPath
    steps: tuple[int, ...]
    """Indices into ``path.steps``."""


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    table: Ipc2152Table,
) -> tuple[list[Violation], int, int]:
    """``(violations, sources checked, sources fired)``."""
    outer = ctx
    ctx = with_overrides(ctx, static, intent, PARAMS)
    model = copper_of(ctx, static, placement, routing)
    sources = _sources(static, model, intent, ctx)
    if not sources:
        outer.not_applicable("no current given: no approved current_paths, net class max_current_a or loads")
        return [], 0, 0

    use_table = ctx.param("model", PARAMS) == "ipc2152_table"
    rises: dict[str, tuple[Decimal, Limit]] = {}

    def rise(net: str) -> tuple[Decimal, Limit]:
        if net not in rises:
            ref = ctx.limit_for("delta_t_c", PARAMS, (net_key(net),))
            rises[net] = (dec(float(ref.value)), ref)
        return rises[net]

    k_ext, k_int = dec(float(ctx.param("k_external", PARAMS))), dec(float(ctx.param("k_internal", PARAMS)))
    internal_as_ext = use_table or bool(ctx.param("internal_as_external", PARAMS))
    last = len(model.layers) - 1
    if model.copper_thickness_default:
        ctx.unknown(
            "CURRENT-WIDTH:copper_thickness_default", "stack-up has no copper thickness; the default is used"
        )

    # routes of every source, in order; pieces collect the current of every route they lie on
    routes = widest_routes(model, sources, ctx)
    pieces: dict[PieceKey, _Piece] = {}
    for src, rpath, cur in routes:
        for step in rpath.steps:
            if step.kind not in ("track", "arc"):
                continue
            piece = pieces.setdefault(piece_key(src.net, step), _Piece(src.net, step.layer, step.width))
            if src.kind == "max_current_a":
                piece.coarse = max(piece.coarse, cur)
            else:
                piece.precise += cur
            piece.source = piece.source or src.key

    # required width per piece
    required: dict[PieceKey, int | None] = {}
    table_missing = False
    for key, piece in sorted(pieces.items()):
        thk = _thickness_nm(model, piece.layer, ctx)
        if use_table:
            w = table.width_nm(piece.current, rise(piece.net)[0], thk)
            if w is None:
                table_missing = True
        else:
            external = piece.layer in (0, last) or internal_as_ext
            w = ipc2221_width_nm(piece.current, rise(piece.net)[0], thk, k_ext if external else k_int)
        required[key] = w
    if table_missing:
        ctx.unknown(
            "CURRENT-WIDTH:ipc2152_table_missing",
            "no IPC-2152 curve for the rise, copper thickness and current of some pieces; not checked",
        )

    # runs: each violating piece belongs to the first route (in order) that holds it
    claimed: set[PieceKey] = set()
    out: list[Violation] = []
    fired: set[str] = set()
    for src, path, _cur in routes:
        runs: list[list[int]] = []
        run: list[int] = []
        for si, step in enumerate(path.steps):
            key = piece_key(src.net, step)
            req = required.get(key)
            if step.kind in ("track", "arc") and req is not None and step.width < req and key not in claimed:
                run.append(si)
            elif run:
                runs.append(run)
                run = []
        if run:
            runs.append(run)
        for r in runs:
            v = _violation(static, model, ctx, src, path, r, pieces, required, rise(src.net), use_table, last)
            out.append(v)
            fired.add(src.key)
            claimed.update(piece_key(src.net, path.steps[i]) for i in r)
    return out, len(sources), len(fired)


def _violation(
    static: BoardStatic,
    model: CopperModel,
    ctx: RuleContext,
    src: Source,
    path: CopperPath,
    run: list[int],
    pieces: Mapping[PieceKey, _Piece],
    required: Mapping[PieceKey, int | None],
    rise: tuple[Decimal, Limit],
    use_table: bool,
    last: int,
) -> Violation:
    dt, rise_ref = rise
    steps = [path.steps[i] for i in run]

    def shortfall(i: int) -> Fraction:
        s = path.steps[i]
        req = required[piece_key(src.net, s)]
        assert req is not None
        return Fraction(req - s.width, req)

    worst = max(run, key=lambda i: (shortfall(i), -i))
    ws = path.steps[worst]
    req = required[piece_key(src.net, ws)]
    assert req is not None
    piece = pieces[piece_key(src.net, ws)]
    graph = model.net(src.net)
    x, y = graph.point(steps[0].a)
    a_fp, b_fp = static.footprints[path.src.fp], static.footprints[path.dst.fp]
    fps = sorted({(a_fp.key, a_fp.ref), (b_fp.key, b_fp.ref)})
    first = steps[0]
    side = "top" if ws.layer == 0 else "bottom" if ws.layer == last else None
    items = tuple(dict.fromkeys(s.item for s in steps))
    return Violation(
        "CURRENT-WIDTH",
        tuple(k for k, _ in fps),
        tuple(r for _, r in fps),
        f"{src.net}|{a_fp.key}.{static.footprints[path.src.fp].pads[path.src.pad].number}"
        f"|{b_fp.key}.{static.footprints[path.dst.fp].pads[path.dst.pad].number}|{first.item}",
        min(s.width for s in steps),
        req,
        "mm",
        (x, y),
        cost=float(shortfall(worst)),
        limit_ref=src.cur_ref
        if src.cur_ref is not None and src.cur_ref.layer == "instance" and rise_ref.layer != "instance"
        else rise_ref,
        side=side,  # type: ignore[arg-type]
        nets=(src.net,),
        pins=(_pin(static, path.src), _pin(static, path.dst)),
        extra={
            "net": src.net,
            "layer": model.layers[ws.layer],
            "current_a": float(piece.current),
            "width": ws.width,
            "required": req,
            "narrowest": min(s.width for s in steps),
            "worst_item": ws.item,
            "items": items,
            "model": "ipc2152_table" if use_table else "ipc2221",
            "delta_t_c": float(dt),
            "source": src.kind,
            "copper_nm": _thickness_nm(model, ws.layer, ctx),
        },
    )


class CurrentWidth:
    id = "CURRENT-WIDTH"
    holds_routing = True  # delta_cost holds copper-dependent findings at their start value
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P1
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks"})

    table: Ipc2152Table = DEFAULT_TABLE
    """IPC-2152 curves for the ``ipc2152_table`` model. A class attribute, because a rule keeps no per-run
    state; every run shares it, and a subclass may name another table."""

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        out, _, _ = _evaluate(static, placement, routing, intent, ctx, self.table)
        if ctx.not_applicable_reason is not None:
            return []
        out.sort(key=lambda v: (v.discriminator, v.ids))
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
        """Instances are the places a current was given (a current path, or a net of a net class)."""
        _, checked, fired = _evaluate(static, placement, routing, intent, ctx, self.table)
        return checked, fired

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return CurrentWidthState()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state

    def hint(self, v: Violation) -> str:
        e = v.extra
        x, y = v.at
        label = "IPC-2221" if e["model"] == "ipc2221" else "the IPC-2152 table"
        return (
            f"{e['net']} carries {float(e['current_a']):g} A (intent): track on {e['layer']} near "
            f"({nm_to_mm(x):.2f}, {nm_to_mm(y):.2f}) is {nm_to_mm(int(e['narrowest'])):.2f} mm wide, "
            f"{label} needs "
            f"{nm_to_mm(int(e['required'])):.2f} mm for a rise of {float(e['delta_t_c']):g} C on "
            f"{nm_to_mm(int(e['copper_nm'])) * 1000:g} um copper (parallel copper is not summed)."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [
            FixAction(
                "widen_track",
                {
                    "uuid": str(v.extra["worst_item"]),
                    "net": str(v.extra["net"]),
                    "width_mm": nm_to_mm(int(v.extra["required"])),
                },
            )
        ]


REGISTRY.register(CurrentWidth())
