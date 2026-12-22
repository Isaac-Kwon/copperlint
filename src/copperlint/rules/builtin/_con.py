"""Shared base of the generic constraint rules (``CON-*``): reading approved ``constraints`` entries of one
kind, resolving what they name, and the placement-stage machinery (full evaluation, exact ``delta_cost``).

A constraint rule turns every approved entry of its kind into *items* (one per entry, or one per entry and
part). An item names the footprint rows it depends on, so a move only re-evaluates the items that contain
a moved row, and the sum of the deltas equals the full evaluation. Entries that cannot be used (a bound part
changed, a name that resolves to nothing, a field of the wrong type) are listed as unknowns and skipped;
the other entries are still judged. Nothing here reads a file or the network.

The module name starts with an underscore, so the rule loader does not import it.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm
from copperlint.intent.evidence import citations_of, stale_parts
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Side,
    Tier,
    Unit,
    Violation,
)
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._soft_common import Pose, fact_components, poses
from copperlint.rules.tokens import resolve_token

SECTION = "constraints"
WILDCARD = "*"
MM = 1_000_000
DNP_ATTRIBUTES = frozenset({"dnp", "board_only"})

PoseOf = Callable[[int], Pose]


class FieldError(Exception):
    """An entry field that is missing or of the wrong type; the entry is skipped and listed as unknown."""


@dataclass(frozen=True, slots=True)
class Entry:
    """One approved ``constraints`` entry of the rule's kind."""

    id: str
    data: Mapping[str, Any]
    cited: bool

    @property
    def ref(self) -> str:
        return f"{SECTION}/{self.id}"

    def limit(self, field: str, value: float | int | str) -> Limit:
        """The value the rule compared against: a field of this entry, in the entry's unit."""
        return Limit(field, value, "instance", self.ref, None, (), self.cited)


@dataclass(frozen=True, slots=True)
class Val:
    """Result of one item: what was measured (base units), the unweighted cost (0 = not firing) and a few
    integers the violation needs (which pads were nearest, ...)."""

    measured: int
    cost: float
    info: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Item:
    """Base of the per-rule items: the entry and the footprint rows its value depends on."""

    entry: Entry
    rows: tuple[int, ...]


# --------------------------------------------------------------------------- reading entries


def approved_entries(rule_id: str, intent: Mapping[str, Any]) -> list[tuple[int, Mapping[str, Any]]]:
    """Approved entries of kind ``rule_id`` with their position in the section."""
    out: list[tuple[int, Mapping[str, Any]]] = []
    for n, e in enumerate(approved(intent, SECTION)):
        if e.get("kind") == rule_id:
            out.append((n, e))
    return out


def usable_entries(
    rule_id: str, static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, record: bool
) -> list[Entry]:
    """Approved entries of the kind that are not stale; a stale one is an unknown and is not applied."""
    out: list[Entry] = []
    seen: set[str] = set()
    for n, e in approved_entries(rule_id, intent):
        eid = str(e.get("id", f"entry{n}"))
        if eid in seen:
            continue
        seen.add(eid)
        stale = stale_parts(e, static)
        if stale:
            if record:
                ctx.unknown(
                    "override_stale",
                    f"{SECTION}/{eid}: bound part changed ({', '.join(stale)}); constraint not applied",
                    ids=tuple(stale),
                )
            continue
        out.append(Entry(eid, e, bool(citations_of(e))))
    return out


def skip(rule_id: str, entry: Entry, ctx: RuleContext, record: bool, why: str) -> None:
    if record:
        ctx.unknown(f"{rule_id}:entry", f"{entry.ref}: {why}")


def num(entry: Entry, name: str, *, minimum: float | None = 0.0, required: bool = False) -> float | None:
    """A numeric field. ``None`` when absent (``FieldError`` when required); ``FieldError`` when it is not a
    finite number or below ``minimum``."""
    raw = entry.data.get(name)
    if raw is None:
        if required:
            raise FieldError(f"{name} is missing")
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise FieldError(f"{name} must be a number")
    if minimum is not None and raw < minimum:
        raise FieldError(f"{name} must be at least {minimum:g}")
    return float(raw)


def mm_field(entry: Entry, name: str, *, required: bool = False) -> int | None:
    """A length field in nm."""
    v = num(entry, name, required=required)
    return None if v is None else mm_to_nm(v)


def choice(entry: Entry, name: str, allowed: Sequence[str], default: str | None = None) -> str:
    raw = entry.data.get(name, default)
    if not isinstance(raw, str) or raw not in allowed:
        raise FieldError(f"{name} must be one of {', '.join(allowed)}")
    return raw


# --------------------------------------------------------------------------- resolving names


def part_row(static: BoardStatic, intent: Mapping[str, Any], token: object, what: str) -> int:
    """Row of the part a token names; ``FieldError`` when it names none or several."""
    if not isinstance(token, str) or not token:
        raise FieldError(f"{what} is missing")
    row = resolve_token(static, intent, token)
    if row is None:
        raise FieldError(f"{what} {token!r} names no single part")
    return row


def pads_of(fp: Footprint, pin: str) -> tuple[int, ...]:
    """Pad indices a pin text names: pads with that number, else pads with that pin function."""
    by_number = tuple(i for i, p in enumerate(fp.pads) if p.number == pin)
    if by_number:
        return by_number
    return tuple(i for i, p in enumerate(fp.pads) if p.pinfunction == pin)


def endpoint(
    static: BoardStatic, intent: Mapping[str, Any], token: object, what: str
) -> tuple[int, tuple[int, ...] | None, str | None]:
    """``(row, pad indices or None for the whole part, pin text or None)`` of a part or pin token."""
    if not isinstance(token, str) or not token:
        raise FieldError(f"{what} is missing")
    comp, dot, pin = token.partition(".")
    row = part_row(static, intent, comp, what)
    if not dot:
        return row, None, None
    pads = pads_of(static.footprints[row], pin)
    if not pads:
        raise FieldError(f"{what} {token!r}: {static.footprints[row].ref} has no pin {pin!r}")
    return row, pads, pin


def pin_pair(
    static: BoardStatic, intent: Mapping[str, Any], data: Mapping[str, Any]
) -> tuple[int, tuple[int, ...], str, int, tuple[int, ...], str, str]:
    """``(from row, from pads, from pin, to row, to pads, to pin, net)`` of an entry's ``from`` / ``to`` pins.

    Both ends must be pins on different parts, all on exactly one net, and that net must be the entry's
    ``net`` when one is given; else ``FieldError``. One definition for CON-NET-LEN and for the rules
    that ask which net a length entry owns.
    """
    ra, pa, pin_a = endpoint(static, intent, data.get("from"), "from")
    rb, pb, pin_b = endpoint(static, intent, data.get("to"), "to")
    if pa is None or pb is None or pin_a is None or pin_b is None:
        raise FieldError("from and to must be pins")
    if ra == rb:
        raise FieldError("from and to are on the same part")
    nets = {static.footprints[ra].pads[i].net for i in pa} | {static.footprints[rb].pads[i].net for i in pb}
    if len(nets) != 1 or None in nets:
        raise FieldError("from and to are not on one net")
    net = str(next(iter(nets)))
    if data.get("net") is not None and data.get("net") != net:
        raise FieldError(f"from and to are on {net}, not {data.get('net')}")
    return ra, pa, pin_a, rb, pb, pin_b, net


def component_rows(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    entry: Entry,
    exclude: frozenset[int] = frozenset(),
    *,
    record: bool,
    rule_id: str,
) -> list[int]:
    """Rows the entry's ``components`` list names, sorted. ``["*"]`` is every part except ``exclude``,
    mechanical parts and parts that are not assembled. A token that names no single part is an unknown (the
    others are kept)."""
    raw = as_list(entry.data.get("components"))
    if not raw:
        raise FieldError("components is empty")
    rows: set[int] = set()
    for tok in raw:
        if tok == WILDCARD:
            roles = fact_components(ctx.facts)
            for i, fp in enumerate(static.footprints):
                if i in exclude or DNP_ATTRIBUTES & set(fp.attributes):
                    continue
                if str(roles.get(fp.key, {}).get("role")) == "mechanical":
                    continue
                rows.add(i)
            continue
        row = resolve_token(static, intent, str(tok))
        if row is None:
            if record:
                ctx.unknown(f"{rule_id}:token", f"{entry.ref}: {tok!r} names no single part")
            continue
        if row not in exclude:
            rows.add(row)
    return sorted(rows)


def pin_text(fp: Footprint, pad_index: int) -> str:
    return f"{fp.ref}.{fp.pads[pad_index].number}"


# --------------------------------------------------------------------------- geometry shared by the rules


def unit_step(dx: int, dy: int, length: int) -> tuple[int, int]:
    """``(dx, dy)`` scaled to ``length`` nm along its direction (rounded to the nearest nm); +x when the
    vector is zero."""
    if dx == 0 and dy == 0:
        return length, 0
    norm = math.isqrt(dx * dx + dy * dy)
    norm = max(norm, 1)
    return (div_round(dx * length, norm), div_round(dy * length, norm))


def mm(nm: int) -> float:
    return nm / MM


def over_cost(measured: int, limit: int) -> float:
    """Relative excess over an upper bound; a zero bound is measured against 1 mm."""
    return (measured - limit) / (limit if limit > 0 else MM)


# --------------------------------------------------------------------------- the rule base


@dataclass(frozen=True)
class ConState(RuleState):
    static: BoardStatic
    aux: Any
    items: tuple[Any, ...]
    by_row: Mapping[int, tuple[int, ...]]
    pose: tuple[Pose, ...]
    values: tuple[Val, ...]
    weight: float


class ConRule:
    """Placement-stage constraint rule. A subclass sets ``id``, ``unit``, ``params`` and implements
    ``build`` (entries to items), ``measure`` (one item at a pose), ``violation``, ``hint`` and
    ``fix_actions``."""

    id: ClassVar[str]
    unit: ClassVar[Unit]
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = {}
    needs: frozenset[str] = frozenset()

    # ---- to implement
    def build(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        record: bool,
    ) -> tuple[list[Any], Any]:
        """``(items, aux)``: the items of every usable entry, and anything pose independent ``measure``
        needs (a size constant, the board thickness)."""
        raise NotImplementedError

    def measure(self, static: BoardStatic, aux: Any, item: Any, pose: PoseOf) -> Val:
        raise NotImplementedError

    def violation(
        self, static: BoardStatic, placement: Placement, aux: Any, item: Any, val: Val, pose: PoseOf
    ) -> Violation:
        raise NotImplementedError

    def hint(self, v: Violation) -> str:
        raise NotImplementedError

    def fix_actions(self, v: Violation) -> list[FixAction]:
        raise NotImplementedError

    # ---- shared
    def _state(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> ConState:
        items, aux = self.build(static, placement, routing, intent, ctx, True)
        pose = poses(placement)
        by_row: dict[int, list[int]] = {}
        for i, it in enumerate(items):
            for r in it.rows:
                by_row.setdefault(r, []).append(i)
        values = tuple(self.measure(static, aux, it, pose.__getitem__) for it in items)
        return ConState(
            static,
            aux,
            tuple(items),
            {r: tuple(v) for r, v in by_row.items()},
            pose,
            values,
            ctx.weight,
        )

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        if not approved_entries(self.id, intent):
            ctx.not_applicable(f"the intent has no {self.id} constraints")
            return []
        s = self._state(static, placement, routing, intent, ctx)
        return [
            self.violation(static, placement, s.aux, it, v, s.pose.__getitem__)
            for it, v in zip(s.items, s.values, strict=True)
            if v.cost > 0.0
        ]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the items of the usable entries (an entry, or an entry and one of its parts)."""
        items, _ = self.build(static, placement, routing, intent, ctx, False)
        return len(items), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return self._state(static, placement, routing, intent, ctx)

    def _after(self, state: ConState, move: Move) -> dict[int, Val]:
        new = {r: (move.x[k], move.y[k], move.rot[k], move.side[k]) for k, r in enumerate(move.rows)}

        def pose(row: int) -> Pose:
            return new.get(row) or state.pose[row]

        touched = sorted({i for r in move.rows for i in state.by_row.get(r, ())})
        return {i: self.measure(state.static, state.aux, state.items[i], pose) for i in touched}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the weighted cost: only the items that depend on a moved part are recomputed."""
        assert isinstance(state, ConState)
        after = self._after(state, move)
        old = math.fsum(state.values[i].cost for i in after)
        new = math.fsum(v.cost for v in after.values())
        return Delta(0, 0, state.weight * (new - old))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, ConState)
        after = self._after(state, move)
        pose = list(state.pose)
        for k, r in enumerate(move.rows):
            pose[r] = (move.x[k], move.y[k], move.rot[k], move.side[k])
        values = tuple(after.get(i, v) for i, v in enumerate(state.values))
        return ConState(state.static, state.aux, state.items, state.by_row, tuple(pose), values, state.weight)


def sides_of(rows: Sequence[int], pose: PoseOf) -> Side:
    found = {pose(r)[3] for r in rows}
    return "both" if len(found) == 2 else ("bottom" if found == {1} else "top")
