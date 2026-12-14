# ruff: noqa: E501
"""PWR-NECK: a power path does not narrow locally.

CURRENT-WIDTH judges the absolute ampacity of the copper on a path; this rule judges the shape of the path:
a short narrow piece in an otherwise wide connection is the weakest link, heats first and adds most of the
resistance, even where the narrow piece alone would pass the ampacity check at a low current.

The paths are the ones CURRENT-WIDTH resolves from the approved intent (``current_paths``, ``net_classes``
with ``source`` and ``loads`` or ``max_current_a``): the widest route between the two pins of each pair; the
currents themselves are not read here. Per route the reference width is the length-weighted median width of
its tracks and arcs. A neck is a run of consecutive track or arc pieces narrower than ``min_ratio`` times the
reference whose length, outside the allowed tapers, exceeds ``min_neck_mm``. One finding per neck: net,
layer, narrowest width, reference, length and position. Cost is the neck's ``length * (1 - width / reference)``
over the board's size constant (the root of the summed part areas), so growing the board does not lower it.

Allowed taper: a track may be narrow next to a pin it must enter. Within ``pad_taper_mm`` of an end pad of
the route (measured from the pad's edge, taken as the centre plus half its larger size) whose smaller
dimension is below the reference width, narrow copper is not a neck.

Out of scope for now (follow-up): pours and zone necks (a track leaving a pour through a narrow isthmus,
the width of a pour between two cut-outs), thermal-relief spokes, vias and pads as links of the path.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from copperlint.copper import CopperModel, CopperPath, PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, InstanceKey, KeyKind, Param, RuleContext, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.builtin._soft_common import courtyard_l0
from copperlint.rules.builtin.current_width import PieceKey, current_routes, piece_key
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PWR-NECK"
_KEYS: frozenset[KeyKind] = frozenset({"net"})

PARAMS: Mapping[str, Param] = {
    "min_ratio": Param(
        0.5,
        "ratio",
        "(heuristic) a piece narrower than this share of the path's median width is a neck; at half the "
        "width a piece has twice the resistance per length and a quarter of the cross-section margin of "
        "the rest, no standard fixes the share",
        minimum=0.01,
        keys=_KEYS,
        stricter="higher",
    ),
    "min_neck_mm": Param(
        0.2,
        "mm",
        "(heuristic) shortest narrow run reported; a shorter one is a joint or a pad entry, not a neck",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "pad_taper_mm": Param(
        1.0,
        "mm",
        "(heuristic) narrow copper this close to the edge of a thin pad of the path is a pin entry, not a neck; "
        "only a pad whose smaller dimension is below the reference width qualifies",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class _Zones:
    """Offsets along the route (nm) that the pad tapers cover: ``[0, start]`` and ``[length - end, length]``."""

    start: int
    end: int


def _pad_zone(model: CopperModel, ref: PadRef, ref_width: int, taper: int) -> int:
    """Taper reach of an end pad measured from its centre, 0 when the pad is not thin."""
    x0, y0, x1, y1 = model.pad(ref).ring.bbox
    if min(x1 - x0, y1 - y0) >= ref_width:
        return 0
    return taper + max(x1 - x0, y1 - y0) // 2


def _reference(path: CopperPath) -> int | None:
    """Length-weighted median width of the tracks and arcs of the route."""
    return pp.weighted_median([(s.width, s.length) for s in path.steps if s.kind in ("track", "arc")])


def _runs(path: CopperPath, ref: int, ratio: Fraction, zones: _Zones) -> list[list[tuple[int, int]]]:
    """Runs of consecutive narrow pieces: per run a list of ``(step index, length outside the tapers)``."""
    runs: list[list[tuple[int, int]]] = []
    run: list[tuple[int, int]] = []
    off = 0
    for i, s in enumerate(path.steps):
        s0, s1 = off, off + s.length
        off = s1
        narrow = s.kind in ("track", "arc") and s.width * ratio.denominator < ref * ratio.numerator
        if not narrow:
            if run:
                runs.append(run)
                run = []
            continue
        inside = max(0, min(s1, zones.start) - s0) + max(0, s1 - max(s0, path.length - zones.end))
        run.append((i, max(0, s.length - inside)))
    if run:
        runs.append(run)
    return runs


def _pin(static: BoardStatic, ref: PadRef) -> str:
    fp = static.footprints[ref.fp]
    return f"{fp.ref}.{fp.pads[ref.pad].number}"


class PwrNeck(sw.RoutedRule):
    id = RULE_ID
    params: Mapping[str, Param] = PARAMS
    not_applicable_reason = (
        "no current path to judge: no approved current_paths, net class max_current_a or loads"
    )

    def evaluate(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> tuple[list[Violation], int, int]:
        ctx = with_overrides(ctx, static, intent, PARAMS)
        model, routes = current_routes(static, placement, routing, intent, ctx)
        if not routes:
            return [], 0, 0
        l0 = max(courtyard_l0(static, placement.outline), 1)
        found: list[Violation] = []
        claimed: set[PieceKey] = set()
        checked = 0
        for src, path, _cur in routes:
            ref = _reference(path)
            if ref is None:
                continue
            checked += 1
            keys: list[InstanceKey] = [net_key(src.net)]
            r_ref = ctx.limit_for("min_ratio", PARAMS, keys)
            ratio = pp.frac(float(r_ref.value))
            min_neck = mm_to_nm(float(ctx.limit_for("min_neck_mm", PARAMS, keys).value))
            taper = mm_to_nm(float(ctx.limit_for("pad_taper_mm", PARAMS, keys).value))
            zones = _Zones(_pad_zone(model, path.src, ref, taper), _pad_zone(model, path.dst, ref, taper))
            limit = (ratio.numerator * ref) // ratio.denominator
            for run in _runs(path, ref, ratio, zones):
                keys_run = [piece_key(src.net, path.steps[i]) for i, _ in run]
                if all(k in claimed for k in keys_run):
                    continue
                length = sum(ln for _, ln in run)
                if length <= min_neck:
                    continue
                claimed.update(keys_run)
                found.append(_violation(static, model, src.net, path, run, ref, limit, length, l0, r_ref))
        found.sort(key=lambda v: (v.discriminator, v.ids))
        return found, checked, 1

    def hint(self, v: Violation) -> str:
        e = v.extra
        x, y = v.at
        return (
            f"{e['net']} narrows to {fmt_mm(int(e['width']))} mm on {e['layer']} near "
            f"({nm_to_mm(x):.2f}, {nm_to_mm(y):.2f}) for {fmt_mm(int(e['length']))} mm, against "
            f"{fmt_mm(int(e['reference']))} mm along the rest of the path; widen the narrow piece."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [
            FixAction(
                "widen_track",
                {
                    "uuid": str(v.extra["worst_item"]),
                    "net": str(v.extra["net"]),
                    "width_mm": nm_to_mm(int(v.extra["reference"])),
                },
            )
        ]


def _violation(
    static: BoardStatic,
    model: CopperModel,
    net: str,
    path: CopperPath,
    run: list[tuple[int, int]],
    ref: int,
    limit: int,
    length: int,
    l0: int,
    limit_ref: Any,
) -> Violation:
    steps = [path.steps[i] for i, _ in run]
    worst = min(run, key=lambda t: (path.steps[t[0]].width, t[0]))
    ws = path.steps[worst[0]]
    first = path.points[run[0][0]]
    a_fp, b_fp = static.footprints[path.src.fp], static.footprints[path.dst.fp]
    fps = sorted({(a_fp.key, a_fp.ref), (b_fp.key, b_fp.ref)})
    last = len(model.layers) - 1
    area = sum(Fraction(ln * (ref - path.steps[i].width), ref) for i, ln in run)
    return Violation(
        RULE_ID,
        tuple(k for k, _ in fps),
        tuple(r for _, r in fps),
        f"{net}|{a_fp.key}.{a_fp.pads[path.src.pad].number}|{b_fp.key}.{b_fp.pads[path.dst.pad].number}|{steps[0].item}",
        ws.width,
        limit,
        "mm",
        (first.x, first.y),
        cost=float(area / l0),
        side="top" if ws.layer == 0 else "bottom" if ws.layer == last else None,  # type: ignore[arg-type]
        nets=(net,),
        pins=(_pin(static, path.src), _pin(static, path.dst)),
        extra={
            "net": net,
            "layer": model.layers[ws.layer],
            "width": ws.width,
            "reference": ref,
            "length": length,
            "worst_item": ws.item,
            "items": tuple(dict.fromkeys(s.item for s in steps)),
        },
        limit_ref=limit_ref,
    )


REGISTRY.register(PwrNeck())
