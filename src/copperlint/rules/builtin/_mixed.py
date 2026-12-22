"""Shared reading of the mixed-signal intent sections for AN-DIG-UNDER, MS-DIG-AWAY, MS-STACK-OVERLAP,
STAR-TIE, STAR-RETURN, MS-PIN-GND, REF-TOPO and REF-KELVIN.

``data_converters``, ``references`` and ``ground_domains`` name the parts, pins and nets the rules measure
against; ``net_classes`` kinds and ``partitions`` say which nets are analog or digital. Nothing is guessed
from net names here: a rule with no approved entry in its sections is not applicable. Pure; no I/O."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any

from copperlint.copper import CopperModel, PadRef
from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, as_map, facts_nets, pad_centre
from copperlint.rules.builtin._routed import pad_ref_of_pin
from copperlint.rules.tokens import resolve_token

GROUND_FUNCTION = re.compile(r"^(A|D|P|S|REF)?GND\w*$|^VSS\w*$|^GROUND\w*$", re.IGNORECASE)
ANALOG_KINDS = frozenset({"analog", "sensitive"})
DIGITAL_KINDS = frozenset({"clock", "high_speed"})
_PASSIVE_ROLES = frozenset({"passive", "capacitor", "resistor", "inductor", "mechanical"})


def roles_of(facts: Mapping[str, Any]) -> dict[str, str]:
    return {str(c.get("id")): str(c.get("role", "")) for c in as_list(facts.get("components"))}


def pad_name(static: BoardStatic, ref: PadRef) -> str:
    fp = static.footprints[ref.fp]
    return f"{fp.ref}.{fp.pads[ref.pad].number}"


def net_of(static: BoardStatic, ref: PadRef) -> str | None:
    return static.footprints[ref.fp].pads[ref.pad].net


def pins(
    static: BoardStatic,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    key: str,
    ctx: RuleContext,
    rule_id: str,
    eid: str,
) -> list[PadRef]:
    """Pads of a list of pin tokens; a token that names no pad is an unknown, not a guess."""
    out: list[PadRef] = []
    for tok in as_list(entry.get(key)):
        ref, why = pad_ref_of_pin(static, intent, str(tok))
        if ref is None:
            ctx.unknown(f"{rule_id}:pin_missing", f"{eid}: {why}")
        else:
            out.append(ref)
    return out


def one_pin(
    static: BoardStatic,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    key: str,
    ctx: RuleContext,
    rule_id: str,
    eid: str,
) -> PadRef | None:
    found = pins(static, intent, entry, key, ctx, rule_id, eid) if entry.get(key) is not None else []
    if not isinstance(entry.get(key), str):
        return found[0] if found else None
    ref, why = pad_ref_of_pin(static, intent, str(entry[key]))
    if ref is None:
        ctx.unknown(f"{rule_id}:pin_missing", f"{eid}: {why}")
    return ref


# --------------------------------------------------------------------------- data converters


@dataclass(frozen=True, slots=True)
class Converter:
    id: str
    row: int
    analog: tuple[PadRef, ...]
    reference: tuple[PadRef, ...]
    digital: tuple[PadRef, ...]
    clock: tuple[PadRef, ...]
    ground: tuple[PadRef, ...]
    policy: str | None
    analog_ground_nets: tuple[str, ...]
    digital_ground_nets: tuple[str, ...]
    output: tuple[PadRef, ...] = ()
    analog_supply: tuple[PadRef, ...] = ()
    digital_supply: tuple[PadRef, ...] = ()
    supply: str | None = None
    analog_supply_filter: str | None = None


def read_converters(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, rule_id: str
) -> list[Converter]:
    out: list[Converter] = []
    for n, e in enumerate(approved(intent, "data_converters")):
        eid = str(e.get("id", f"converter{n}"))
        row = resolve_token(static, intent, str(e.get("part", "")))
        if row is None:
            ctx.unknown(
                f"{rule_id}:token", f"data_converters/{eid}: part {e.get('part')!r} names no single part"
            )
            continue
        ground = pins(static, intent, e, "ground_pins", ctx, rule_id, eid)
        if not ground and "ground_pins" not in e:
            ground = [
                PadRef(row, i)
                for i, p in enumerate(static.footprints[row].pads)
                if p.net is not None and p.pinfunction and GROUND_FUNCTION.match(p.pinfunction)
            ]
        policy = e.get("ground_pin_policy")
        out.append(
            Converter(
                eid,
                row,
                tuple(pins(static, intent, e, "analog_pins", ctx, rule_id, eid)),
                tuple(pins(static, intent, e, "reference_pins", ctx, rule_id, eid)),
                tuple(pins(static, intent, e, "digital_pins", ctx, rule_id, eid)),
                tuple(pins(static, intent, e, "clock_pins", ctx, rule_id, eid)),
                tuple(ground),
                str(policy) if isinstance(policy, str) else None,
                tuple(str(x) for x in as_list(e.get("analog_ground_nets"))),
                tuple(str(x) for x in as_list(e.get("digital_ground_nets"))),
                tuple(pins(static, intent, e, "output_pins", ctx, rule_id, eid)),
                tuple(pins(static, intent, e, "analog_supply_pins", ctx, rule_id, eid)),
                tuple(pins(static, intent, e, "digital_supply_pins", ctx, rule_id, eid)),
                str(e["supply"]) if isinstance(e.get("supply"), str) else None,
                str(e["analog_supply_filter"]) if isinstance(e.get("analog_supply_filter"), str) else None,
            )
        )
    return out


# --------------------------------------------------------------------------- references


@dataclass(frozen=True, slots=True)
class Reference:
    id: str
    row: int
    output: PadRef | None
    ground: PadRef | None
    loads: tuple[PadRef, ...]
    returns: PadRef | None
    caps: tuple[int, ...]
    """Rows of the declared capacitors; empty = every capacitor on the reference net."""
    internal: bool = False
    """``part`` is a converter that makes its own reference: ``output_pin`` is its reference output (or the
    bypass pin of the internal reference) and ``load_pins`` are its reference inputs."""


def read_references(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, rule_id: str
) -> list[Reference]:
    out: list[Reference] = []
    for n, e in enumerate(approved(intent, "references")):
        eid = str(e.get("id", f"reference{n}"))
        row = resolve_token(static, intent, str(e.get("part", "")))
        if row is None:
            ctx.unknown(f"{rule_id}:token", f"references/{eid}: part {e.get('part')!r} names no single part")
            continue
        caps: list[int] = []
        for tok in as_list(e.get("caps")):
            r = resolve_token(static, intent, str(tok))
            if r is None:
                ctx.unknown(f"{rule_id}:token", f"references/{eid}: cap {tok!r} names no single part")
            else:
                caps.append(r)
        out.append(
            Reference(
                eid,
                row,
                one_pin(static, intent, e, "output_pin", ctx, rule_id, eid),
                one_pin(static, intent, e, "ground_pin", ctx, rule_id, eid),
                tuple(pins(static, intent, e, "load_pins", ctx, rule_id, eid)),
                one_pin(static, intent, e, "return_pin", ctx, rule_id, eid),
                tuple(caps),
                e.get("internal") is True,
            )
        )
    return out


def is_capacitor(ref: str, role: str | None) -> bool:
    return bool(re.match(r"^C[A-Za-z_]*\d", ref)) and role in (None, "passive", "capacitor", "decap")


# --------------------------------------------------------------------------- ground domains


@dataclass(frozen=True, slots=True)
class GroundDomain:
    id: str
    domains: tuple[tuple[str, tuple[str, ...]], ...]
    """``(name, nets)`` per domain, nets expanded against the board's net names."""
    bridge_rows: tuple[int, ...]
    bridge_kind: str | None
    star_row: int | None
    star_pad: PadRef | None
    sense: tuple[PadRef, ...]
    returns: tuple[PadRef, ...]
    roles: tuple[tuple[str, str], ...] = ()
    """``(domain name, role)`` for the domains that give one."""

    def role_nets(self, role: str) -> tuple[str, ...]:
        names = {n for n, r in self.roles if r == role}
        return tuple(sorted(n for name, ns in self.domains if name in names for n in ns))

    def nets(self) -> frozenset[str]:
        return frozenset(n for _, ns in self.domains for n in ns)

    def domain_of(self, net: str | None) -> str | None:
        for name, ns in self.domains:
            if net in ns:
                return name
        return None


def expand_nets(static: BoardStatic, patterns: object) -> list[str]:
    names = [n.name for n in static.nets]
    out: list[str] = []
    for p in as_list(patterns):
        text = str(p)
        if any(c in text for c in "*?["):
            out.extend(n for n in names if fnmatchcase(n, text))
        elif text in static.net_index:
            out.append(text)
    return sorted(set(out))


def read_ground_domains(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, rule_id: str
) -> list[GroundDomain]:
    out: list[GroundDomain] = []
    for n, e in enumerate(approved(intent, "ground_domains")):
        eid = str(e.get("id", f"domain{n}"))
        domains: list[tuple[str, tuple[str, ...]]] = []
        droles: list[tuple[str, str]] = []
        for d in as_list(e.get("domains")):
            dm = as_map(d)
            nets = expand_nets(static, dm.get("nets"))
            if nets:
                domains.append((str(dm.get("name")), tuple(nets)))
                if isinstance(dm.get("role"), str):
                    droles.append((str(dm.get("name")), str(dm["role"])))
        if not domains:
            ctx.unknown(f"{rule_id}:domains", f"ground_domains/{eid}: no domain has a net on the board")
            continue
        bridge = as_map(e.get("bridge"))
        rows: list[int] = []
        for tok in as_list(bridge.get("parts")):
            r = resolve_token(static, intent, str(tok))
            if r is None:
                ctx.unknown(
                    f"{rule_id}:token", f"ground_domains/{eid}: bridge part {tok!r} names no single part"
                )
            else:
                rows.append(r)
        star_row: int | None = None
        star_pad: PadRef | None = None
        star = e.get("star_point")
        if isinstance(star, str):
            ref, _ = pad_ref_of_pin(static, intent, star)
            if ref is not None:
                star_pad, star_row = ref, ref.fp
            else:
                star_row = resolve_token(static, intent, star)
                if star_row is None:
                    ctx.unknown(
                        f"{rule_id}:token", f"ground_domains/{eid}: star_point {star!r} names nothing"
                    )
        kind = bridge.get("kind")
        out.append(
            GroundDomain(
                eid,
                tuple(domains),
                tuple(rows),
                str(kind) if isinstance(kind, str) else None,
                star_row,
                star_pad,
                tuple(pins(static, intent, e, "sense_pins", ctx, rule_id, eid)),
                tuple(pins(static, intent, e, "return_pins", ctx, rule_id, eid)),
                tuple(droles),
            )
        )
    return out


# --------------------------------------------------------------------------- net domains


@dataclass(frozen=True, slots=True)
class NetDomains:
    analog: frozenset[str]
    digital: frozenset[str]
    ground: frozenset[str]
    claimed_analog: frozenset[str] = frozenset()
    """Every net some analog claim names, those also claimed digital or as ground included (``analog`` leaves
    them out)."""


def net_domains(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> NetDomains:
    """Which nets count as analog and which as digital, from approved intent only.

    Analog: ``net_classes`` of kind analog / sensitive, the nets of converter analog and reference pins, of
    reference outputs, and signal nets that touch only analog-partition parts among the active ones.
    Digital: ``net_classes`` of kind clock / high_speed, converter digital and clock pins, and signal nets
    touching only digital-partition parts. A net claimed by both sides is neither (an unknown says so).
    Ground and power nets (facts) are never either.
    """
    kinds = facts_nets(ctx.facts)
    roles = roles_of(ctx.facts)
    ground = {n for n, k in kinds.items() if k == "ground"}
    skip = {n for n, k in kinds.items() if k in ("ground", "power")}
    for gd in read_ground_domains(static, intent, quiet(ctx), "MIXED"):
        ground |= gd.nets()
    analog: set[str] = set()
    digital: set[str] = set()
    for e in approved(intent, "net_classes"):
        k = e.get("kind")
        nets = expand_nets(static, e.get("nets"))
        if k in ANALOG_KINDS:
            analog.update(nets)
        elif k in DIGITAL_KINDS:
            digital.update(nets)
    q = quiet(ctx)
    # a converter pin tied to a ground net (an unused or single-ended input, VREFN on the analog ground) is
    # not a signal net: it must not turn the ground net into an analog one
    for c in read_converters(static, intent, q, "MIXED"):
        analog.update(
            n for r in (*c.analog, *c.reference) if (n := net_of(static, r)) is not None and n not in ground
        )
        digital.update(
            n for r in (*c.digital, *c.clock) if (n := net_of(static, r)) is not None and n not in ground
        )
    for rf in read_references(static, intent, q, "MIXED"):
        for r in (rf.output, *rf.loads):
            if r is not None and (n := net_of(static, r)) is not None and n not in ground:
                analog.add(n)
    part_domain: dict[int, str] = {}
    for e in approved(intent, "partitions"):
        k = e.get("kind")
        if k not in ("analog", "digital"):
            continue
        for tok in as_list(e.get("components")):
            r = resolve_token(static, intent, str(tok))
            if r is not None:
                part_domain.setdefault(r, str(k))
    touched: dict[str, set[str]] = {}
    for row, fp in enumerate(static.footprints):
        d = part_domain.get(row)
        if d is None or roles.get(fp.key) in _PASSIVE_ROLES:
            continue
        for p in fp.pads:
            if p.net is not None:
                touched.setdefault(p.net, set()).add(d)
    for net, ds in touched.items():
        if net in skip or len(ds) != 1:
            continue
        (d,) = ds
        (analog if d == "analog" else digital).add(net)
    both = (analog & digital) | ((analog | digital) & ground)
    if both:
        ctx.unknown(
            "MIXED:net_domain_conflict",
            f"nets claimed as both analog and digital or as ground: {sorted(both)}",
        )
    return NetDomains(
        frozenset(analog - both - skip),
        frozenset(digital - both - skip),
        frozenset(ground),
        frozenset(analog - skip),
    )


def quiet(ctx: RuleContext) -> RuleContext:
    """A context view whose unknowns are dropped (the caller reports the entries of its own rule)."""
    from dataclasses import replace

    return replace(ctx, unknowns=[])


# --------------------------------------------------------------------------- positions, shared return copper


def pad_at(static: BoardStatic, placement: Placement, ref: PadRef) -> tuple[int, int]:
    """Board-frame centre of a pad at the current placement."""
    fp = static.footprints[ref.fp]
    pose = (
        int(placement.x[ref.fp]),
        int(placement.y[ref.fp]),
        int(placement.rot[ref.fp]),
        int(placement.side[ref.fp]),
    )
    return pad_centre(fp, ref.pad, pose)


def common_return(model: CopperModel, a: PadRef, b: PadRef, end: PadRef) -> tuple[int, tuple[int, int]] | str:
    """Length of copper the return paths ``a -> end`` and ``b -> end`` share at the ``end`` side, and where
    they join (nm, point); a reason text when one of the paths does not exist (not routed).

    Both paths are shortest copper paths of the one net the pads are on. They end at the same pad; the
    shared stretch runs from the node where ``b``'s path first meets ``a``'s path to ``end``. A solid plane
    gives 0: both leave the plane through their own attachment nodes and meet only at the end pad."""
    net = model.pad_net(end)
    if net is None or model.pad_net(a) != net or model.pad_net(b) != net:
        return "net"
    graph = model.net(net)
    pa = graph.shortest_path(a, end)
    pb = graph.shortest_path(b, end)
    if pa is None or pb is None:
        return "unrouted"
    alias: dict[int, int] = {}
    for pad in (end, a):
        nodes = graph.nodes_of(pad)
        for n in nodes:
            alias[n] = nodes[0]
    hit = pp.shared_length(pb, pa, alias)
    if hit is None:
        return (0, (pa.points[-1].x, pa.points[-1].y))
    off, idx = hit
    return (max(0, pa.length - off), (pa.points[idx].x, pa.points[idx].y))


def victim_nets(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext
) -> dict[str, tuple[str, ...]]:
    """Net name to the intent entries (``data_converters/<id>``, ``references/<id>``) that make it a victim:
    converter analog and reference pins, reference outputs and the converter pins they feed."""
    q = quiet(ctx)
    out: dict[str, list[str]] = {}
    for c in read_converters(static, intent, q, "MIXED"):
        for r in (*c.analog, *c.reference):
            n = net_of(static, r)
            if n is not None:
                out.setdefault(n, []).append(f"data_converters/{c.id}")
    for rf in read_references(static, intent, q, "MIXED"):
        for r in (rf.output, *rf.loads):
            n = net_of(static, r) if r is not None else None
            if n is not None:
                out.setdefault(n, []).append(f"references/{rf.id}")
    return {n: tuple(sorted(set(v))) for n, v in sorted(out.items())}
