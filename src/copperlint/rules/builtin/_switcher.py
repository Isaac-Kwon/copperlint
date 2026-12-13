# ruff: noqa: E501
"""Shared by the switching-regulator rules (PWR-FB-ROUTE, PWR-SW-CLEAR, PWR-SW-SHIELD): the ``regulators``
entries as parts and nets, the nets a switch node must stay away from, and copper-to-copper clearance of a
regulator's power stage. Pure: reads the copper model, writes nothing. The module name starts with an
underscore, so the rule loader does not import it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from copperlint.copper import Capsule, CopperModel, PadRef, Ring
from copperlint.copper.values import CopperPath
from copperlint.core.geometry import courtyards_on_board
from copperlint.core.model import BoardStatic, Placement, Polygon, Routing
from copperlint.rules.base import Delta, Move, Param, Priority, RuleContext, RuleState, Tier, Violation
from copperlint.rules.builtin import _hiz as hz
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._return_common import analog_nets, net_kinds, plane_nets
from copperlint.rules.builtin._routed import pad_ref_of_pin
from copperlint.rules.tokens import resolve_token

SECTION = "regulators"
SENSITIVE_CLASS_KINDS = frozenset({"sensitive", "analog"})
SHIELDINGS = ("shielded", "semi_shielded", "unshielded")


@dataclass(frozen=True, slots=True)
class Regulator:
    id: str
    ic: int
    """Footprint row of the regulator IC."""
    switch_nets: tuple[str, ...]
    inductor: int | None
    input_net: str | None
    output_net: str | None
    feedback_net: str | None
    feedback_pin: PadRef | None
    divider: tuple[int, ...]
    output_caps: tuple[int, ...]
    ignore: frozenset[str]
    extra_sensitive: frozenset[str]
    input_caps: tuple[int, ...] = ()
    inductor_shielding: str | None = None
    """``shielded`` / ``semi_shielded`` / ``unshielded`` as the entry states it; None when absent."""

    @property
    def direct_sense(self) -> bool:
        """A fixed-output part: the feedback pin is tied straight to the output net, no divider between."""
        return (
            self.feedback_net is not None
            and self.output_net is not None
            and self.feedback_net == self.output_net
            and not self.divider
        )


def _rows(static: BoardStatic, intent: Mapping[str, Any], e: Mapping[str, Any], key: str) -> list[int]:
    out: list[int] = []
    for t in as_list(e.get(key)):
        r = resolve_token(static, intent, str(t))
        if r is not None:
            out.append(r)
    return out


def read_regulators(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, rule_id: str
) -> list[Regulator]:
    """Approved ``regulators`` entries whose IC resolves and that name at least one existing switch net,
    sorted by id. Unresolved parts and unknown nets go to ``ctx.unknowns``."""
    out: list[Regulator] = []
    known = {n.name for n in static.nets}
    for n, e in enumerate(approved(intent, SECTION)):
        eid = str(e.get("id", f"regulator{n}"))
        ic = resolve_token(static, intent, str(e.get("ic", "")))
        if ic is None:
            ctx.unknown(f"{rule_id}:token", f"{SECTION}/{eid}: ic {e.get('ic')!r} names no single part")
            continue

        def nets(key: str, eid: str = eid, e: Mapping[str, Any] = e) -> tuple[str, ...]:
            good: list[str] = []
            raw: Any = e.get(key)
            items: list[Any] = [*raw] if isinstance(raw, list) else [raw] if raw else []  # pyright: ignore[reportUnknownVariableType]
            for x in items:
                if str(x) in known:
                    good.append(str(x))
                else:
                    ctx.unknown(f"{rule_id}:net_missing", f"{SECTION}/{eid}: no net named {x}")
            return tuple(good)

        sw = nets("switch_nets")
        if not sw:
            continue
        ind = resolve_token(static, intent, str(e["inductor"])) if e.get("inductor") else None
        fb_pin: PadRef | None = None
        if e.get("feedback_pin"):
            fb_pin, why = pad_ref_of_pin(static, intent, str(e["feedback_pin"]))
            if fb_pin is None:
                ctx.unknown(f"{rule_id}:token", f"{SECTION}/{eid}: {why}")
        fb_net = str(e["feedback_net"]) if e.get("feedback_net") else None
        if fb_net is None and fb_pin is not None:
            fb_net = static.footprints[fb_pin.fp].pads[fb_pin.pad].net
        if fb_net is not None and fb_net not in known:
            ctx.unknown(f"{rule_id}:net_missing", f"{SECTION}/{eid}: no net named {fb_net}")
            fb_net = None
        one = {k: nets(k) for k in ("input_net", "output_net")}
        out.append(
            Regulator(
                eid,
                ic,
                sw,
                ind,
                one["input_net"][0] if one["input_net"] else None,
                one["output_net"][0] if one["output_net"] else None,
                fb_net,
                fb_pin,
                tuple(_rows(static, intent, e, "divider")),
                tuple(_rows(static, intent, e, "output_caps")),
                frozenset(nets("ignore_nets")),
                frozenset(nets("sensitive_nets")),
                tuple(_rows(static, intent, e, "input_caps")),
                str(e["inductor_shielding"]) if e.get("inductor_shielding") in SHIELDINGS else None,
            )
        )
    return sorted(out, key=lambda r: r.id)


def board_sensitive_nets(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> frozenset[str]:
    """Nets sensitive to noise on their own account: the analog nets of the mixed-signal sections and the
    nets of an intent class of kind sensitive or analog."""
    known = {n.name for n in static.nets}
    found: set[str] = set(analog_nets(static, intent, ctx))
    for c in approved(intent, "net_classes"):
        if c.get("kind") in SENSITIVE_CLASS_KINDS:
            found.update(str(x) for x in as_list(c.get("nets")) if str(x) in known)
    return frozenset(found)


def sensitive_nets(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, reg: Regulator
) -> frozenset[str]:
    """Nets the switch node must stay away from: the board's sensitive nets (``board_sensitive_nets``), the
    entry's own ``sensitive_nets`` and its feedback net. Power stage nets (switch, input, output, ignored),
    ground nets and plane nets are never judged."""
    known = {n.name for n in static.nets}
    found: set[str] = set(board_sensitive_nets(static, intent, ctx)) | set(reg.extra_sensitive)
    if reg.feedback_net is not None:
        found.add(reg.feedback_net)
    kinds = net_kinds(ctx)
    skip = set(reg.switch_nets) | set(reg.ignore) | plane_nets(ctx, static)
    skip.update(n for n in (reg.input_net, reg.output_net) if n is not None)
    skip.update(n for n, k in kinds.items() if k == "ground")
    return frozenset(n for n in found if n in known and n not in skip)


def body_ring(static: BoardStatic, placement: Placement, row: int) -> tuple[Ring | None, int]:
    """The part's body as a ring in board coordinates and the side it sits on (0 top, 1 bottom): the mount
    side courtyard when the footprint has one, else the bounding box of its pads grown by nothing."""
    side = int(placement.side[row])
    top, bottom = courtyards_on_board(static, placement, row)
    mount = bottom if side == 1 else top
    if mount:
        pts: Any = np.concatenate([p.pts for p in mount])  # pyright: ignore[reportUnknownMemberType]
        x0, y0, x1, y1 = (
            int(pts[:, 0].min()),
            int(pts[:, 1].min()),
            int(pts[:, 0].max()),
            int(pts[:, 1].max()),
        )
        return Ring(Polygon(np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], dtype=np.int64))), side
    return None, side


def pad_box_ring(model: CopperModel, row: int) -> Ring | None:
    """Bounding box of all pad copper of a footprint (the body proxy of a part without a courtyard)."""
    fp = model.static.footprints[row]
    boxes = [model.pad(PadRef(row, i)).ring.bbox for i, p in enumerate(fp.pads) if p.number]
    if not boxes:
        return None
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    return Ring(Polygon(np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], dtype=np.int64)))


def inductor_body(
    model: CopperModel, static: BoardStatic, placement: Placement, row: int
) -> tuple[Ring | None, int]:
    ring, side = body_ring(static, placement, row)
    return (ring if ring is not None else pad_box_ring(model, row)), side


def path_capsules(path: CopperPath) -> dict[int, list[Capsule]]:
    """The track and arc steps of a copper path as capsules, per copper layer index. Via, pad and zone
    steps carry no shape here (a pad is judged as a pad, a pour has no width on the path)."""
    out: dict[int, list[Capsule]] = {}
    for k, st in enumerate(path.steps):
        if st.kind not in ("track", "arc") or k + 1 >= len(path.points):
            continue
        a, b = path.points[k], path.points[k + 1]
        out.setdefault(st.layer, []).append(Capsule((a.x, a.y), (b.x, b.y), max(st.width, 1)))
    return out


def mount_layer(model: CopperModel, side: int) -> int:
    return len(model.layers) - 1 if side == 1 else 0


def shapes_with_pads(
    model: CopperModel, net: str, layer: int, bbox: tuple[int, int, int, int] | None = None
) -> list[tuple[int | None, hz.Shape]]:
    """Copper of the net on the layer, each shape tagged with its footprint row when it is a pad."""
    out: list[tuple[int | None, hz.Shape]] = [(None, s) for s in model.copper_shapes(net, layer, bbox)]
    for ref in model.net_pads(net):
        pc = model.pad(ref)
        if layer in pc.layers and (bbox is None or pc.ring.box_hits(*bbox)):
            out.append((ref.fp, pc.ring))
    return out


def tagged_gap(
    mine: list[tuple[int | None, hz.Shape]], other: list[tuple[int | None, hz.Shape]], reach: int
) -> tuple[int, tuple[int, int]] | None:
    """Smallest gap below ``reach`` between a shape of ``mine`` and one of ``other``; two pads of one
    footprint are never compared (their spacing is the package's). Returns the gap and a point."""
    best: tuple[int, tuple[int, int]] | None = None
    for fa, a in mine:
        for fb, b in other:
            if fa is not None and fa == fb:
                continue
            got = hz.min_gap([a], [b], reach)
            if got is not None and (best is None or got[0] < best[0]):
                best = got
    return best


# --------------------------------------------------------------------------- rule scaffold


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


class RoutedRule:
    """Scaffold of a routed-only SOFT rule: placement moves do not move copper, so ``delta_cost`` is zero and
    the placer holds the rule at its start value. A subclass sets the class attributes and ``evaluate``."""

    id = ""
    holds_routing = True
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = {}
    needs: frozenset[str] = frozenset({"tracks"})
    not_applicable_reason = "no approved regulators entry"

    def evaluate(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> tuple[list[Violation], int, int]:
        """``(violations, instances checked, entries read)``."""
        raise NotImplementedError

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found, _, entries = self.evaluate(static, placement, routing, intent, ctx)
        if entries == 0:
            ctx.not_applicable(self.not_applicable_reason)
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
        _, checked, _ = self.evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)
