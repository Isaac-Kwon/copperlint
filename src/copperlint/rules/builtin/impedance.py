"""IMPEDANCE: the track width of a controlled-impedance net gives the impedance the intent asks for.

Targets come from approved ``net_classes`` entries: ``impedance_ohm`` (single ended) and
``diff_impedance_ohm`` (a pair of the class), each with an optional ``impedance_tol_pct``. For every track
width in use on a layer the rule computes the impedance from the board stack-up with the closed forms of
``copperlint.core.impedance`` (accuracy stated in each finding) or, where the fab profile carries a width
table row for the layer and target, compares the width with the fab's own number. Three checks:

* ``width``: the impedance of a run of at least ``min_run_mm`` of one width on one layer is off target by
  more than the tolerance (single-ended nets);
* ``pair``: the differential impedance from the pair's width and its measured coupled gap is off target;
* ``neck``: copper narrower than ``neck_ratio`` of the net's nominal width on a layer adds up to more than
  ``neck_max_mm`` (a breakout may neck down briefly and return to nominal).

A layer is judged only with a reference plane next to it (outer layer: the neighbour is a plane; inner
layer: both neighbours are planes, as an offset stripline). Anything else is listed as unknown. Routed-only:
placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import isqrt
from typing import Any, Final

from copperlint.copper import CopperModel
from copperlint.core import impedance as imp
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, KeyKind, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._stack import LayerGeom, layer_geometry
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "IMPEDANCE"
_NETS: Final[frozenset[KeyKind]] = frozenset({"net"})

PARAMS: Mapping[str, Param] = {
    "default_tol_pct": Param(
        10.0,
        "percent",
        "JLCPCB Rigid PCB Capabilities, PCB Specifications: impedance tolerance +-10 % is the standard "
        "(+-5 % on request); a net class sets its own with impedance_tol_pct",
        minimum=0.0,
        keys=_NETS,
        stricter="lower",
    ),
    "min_run_mm": Param(
        2.0,
        "mm",
        "heuristic: shorter runs of one width (breakouts, pad entries) are not judged for impedance",
        minimum=0.0,
        keys=_NETS,
        stricter="higher",
    ),
    "neck_ratio": Param(
        0.8,
        "ratio",
        "heuristic: copper narrower than this share of the nominal width counts as a neck-down",
        minimum=0.0,
        keys=_NETS,
        stricter="higher",
    ),
    "neck_max_mm": Param(
        5.0,
        "mm",
        "heuristic: total neck-down length per net and layer (BGA / connector breakout) "
        "before it is reported",
        minimum=0.0,
        keys=_NETS,
        stricter="lower",
    ),
    "width_tol_pct": Param(
        10.0,
        "percent",
        "heuristic: allowed width deviation from a fab width table row "
        "(the fab states widths, not tolerances)",
        minimum=0.0,
        keys=_NETS,
        stricter="lower",
    ),
    "min_ref_coverage": Param(
        0.5,
        "ratio",
        "provisional default, as RET-VIA: a layer is a reference plane if its plane pours cover at least "
        "this share of the board outline area",
        minimum=0.0,
    ),
    "default_mask_um": Param(
        20.0,
        "um",
        "heuristic: solder mask thickness over an outer-layer trace when the stack-up does not list the mask "
        "(liquid photoimageable mask is commonly 12 to 25 um); 0 turns the mask correction off for "
        "such boards",
        minimum=0.0,
    ),
    "default_mask_dk": Param(
        3.5,
        "ratio",
        "heuristic: relative permittivity of the solder mask when the stack-up does not list it "
        "(commonly quoted 3.2 to 4.0)",
        minimum=1.0,
    ),
    "gap_search_mm": Param(
        1.0,
        "mm",
        "heuristic: edge gap up to which two tracks of a pair count as coupled",
        minimum=0.0,
    ),
}

ANGLE_TOL_MDEG: Final = 5000


@dataclass(frozen=True, slots=True)
class _Target:
    entry: str
    nets: tuple[str, ...]
    z0: float | None
    zdiff: float | None
    tol: float | None
    pairs: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class _Piece:
    a: tuple[int, int]
    b: tuple[int, int]
    width: int
    length: int
    layer: str
    uuid: str


def _targets(intent: Mapping[str, Any], ctx: RuleContext, known: frozenset[str]) -> list[_Target]:
    out: list[_Target] = []
    for e in approved(intent, "net_classes"):
        z0, zd = e.get("impedance_ohm"), e.get("diff_impedance_ohm")
        z0v = float(z0) if isinstance(z0, (int, float)) and not isinstance(z0, bool) else None
        zdv = float(zd) if isinstance(zd, (int, float)) and not isinstance(zd, bool) else None
        if z0v is None and zdv is None:
            continue
        tol_raw = e.get("impedance_tol_pct")
        tol = float(tol_raw) if isinstance(tol_raw, (int, float)) and not isinstance(tol_raw, bool) else None
        nets = tuple(sorted(str(n) for n in as_list(e.get("nets")) if str(n) in known))
        pairs: list[tuple[str, str]] = []
        if zdv is not None:
            have = set(nets)
            seen: set[frozenset[str]] = set()
            for d in approved(intent, "diff_pairs"):
                p, n = str(d.get("p", "")), str(d.get("n", ""))
                if p in have and n in have and frozenset((p, n)) not in seen:
                    pairs.append((p, n))
                    seen.add(frozenset((p, n)))
            for c in as_list(ctx.facts.get("diff_pair_candidates")):
                p, n = str(as_map(c).get("p", "")), str(as_map(c).get("n", ""))
                if p in have and n in have and frozenset((p, n)) not in seen:
                    pairs.append((p, n))
                    seen.add(frozenset((p, n)))
            if not pairs:
                ctx.unknown(
                    f"{RULE_ID}:no_pair",
                    f"net class {e.get('id')}: diff_impedance_ohm set, no pair among its nets",
                )
        out.append(_Target(str(e.get("id", "")), nets, z0v, zdv, tol, tuple(pairs)))
    return out


def _pieces(routing: Routing, nets: frozenset[str]) -> dict[str, list[_Piece]]:
    out: dict[str, list[_Piece]] = defaultdict(list)
    for t in routing.tracks:
        if t.net in nets:
            ln = isqrt((t.end[0] - t.start[0]) ** 2 + (t.end[1] - t.start[1]) ** 2)
            if ln > 0:
                out[str(t.net)].append(_Piece(t.start, t.end, t.width, ln, t.layer, t.uuid or ""))
    for a in routing.arcs:
        if a.net in nets:
            ln = isqrt((a.end[0] - a.start[0]) ** 2 + (a.end[1] - a.start[1]) ** 2)
            if ln > 0:
                out[str(a.net)].append(_Piece(a.start, a.end, a.width, ln, a.layer, a.uuid or ""))
    return out


def _fab_rows(ctx: RuleContext) -> list[Mapping[str, Any]]:
    imp_sec = as_map(ctx.fab.get("impedance"))
    return [as_map(r) for r in as_list(imp_sec.get("width_table"))]


def _row_for(
    rows: Sequence[Mapping[str, Any]], layer: str, z0: float | None, zdiff: float | None, gap_mm: float | None
) -> Mapping[str, Any] | None:
    for r in rows:
        if r.get("layer") != layer:
            continue
        if zdiff is None and z0 is not None and abs(float(r.get("z0_ohm", -1)) - z0) < 0.5:
            return r
        if zdiff is not None and gap_mm is not None and abs(float(r.get("zdiff_ohm", -1)) - zdiff) < 0.5:
            g = r.get("gap_mm")
            if isinstance(g, (int, float)) and abs(float(g) - gap_mm) <= 0.05 * float(g):
                return r
    return None


def _z_single(g: LayerGeom, kind: str, w: int) -> imp.Impedance:
    assert g.below is not None or g.above is not None
    if kind == "microstrip_below":
        assert g.below is not None
        return imp.microstrip(w, g.below.height, g.thickness, g.below.er_milli, g.mask)
    if kind == "microstrip_above":
        assert g.above is not None
        return imp.microstrip(w, g.above.height, g.thickness, g.above.er_milli, g.mask)
    assert g.above is not None and g.below is not None
    er = round(
        (g.above.er_milli * g.above.height + g.below.er_milli * g.below.height)
        / (g.above.height + g.below.height)
    )
    return imp.offset_stripline(w, g.below.height, g.above.height, g.thickness, er)


def _z_pair(g: LayerGeom, kind: str, w: int, gap: int) -> imp.Impedance:
    if kind == "microstrip_below":
        assert g.below is not None
        return imp.diff_microstrip(w, gap, g.below.height, g.thickness, g.below.er_milli, g.mask)
    if kind == "microstrip_above":
        assert g.above is not None
        return imp.diff_microstrip(w, gap, g.above.height, g.thickness, g.above.er_milli, g.mask)
    assert g.above is not None and g.below is not None
    er = round(
        (g.above.er_milli * g.above.height + g.below.er_milli * g.below.height)
        / (g.above.height + g.below.height)
    )
    return imp.diff_stripline(w, gap, g.below.height, g.above.height, g.thickness, er)


def _section_kind(g: LayerGeom, qual: tuple[int, ...], n_layers: int) -> str | None:
    """How the layer is referenced, or None when it cannot be judged."""
    i = g.index
    if i == 0:
        return "microstrip_below" if 1 in qual and g.below is not None else None
    if i == n_layers - 1:
        return "microstrip_above" if i - 1 in qual and g.above is not None else None
    if i - 1 in qual and i + 1 in qual and g.above is not None and g.below is not None:
        return "stripline"
    return None


def _mask_extra(g: LayerGeom) -> dict[str, Any]:
    if g.mask is None:
        return {"mask": "none"}
    return {
        "mask": g.mask_source,
        "mask_um": g.mask.thickness / 1000.0,
        "mask_dk": g.mask.er_milli / 1000.0,
    }


@dataclass(frozen=True, slots=True)
class _Finding:
    check: str
    key: str
    net: str
    nets: tuple[str, ...]
    layer: str
    at: tuple[int, int]
    measured: int
    limit: int
    unit: str
    cost: float
    limit_ref: Limit
    extra: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _Analysis:
    findings: tuple[_Finding, ...]
    judged: int


def _weighted_mode(items: Sequence[tuple[int, int]]) -> int:
    tot: dict[int, int] = defaultdict(int)
    for w, ln in items:
        tot[w] += ln
    return sorted(tot, key=lambda w: (-tot[w], w))[0]


def _longest_mid(pieces: Sequence[_Piece]) -> tuple[int, int]:
    p = sorted(pieces, key=lambda q: (-q.length, q.a, q.b))[0]
    return ((p.a[0] + p.b[0]) // 2, (p.a[1] + p.b[1]) // 2)


def _analyse(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> _Analysis | None:
    outer = ctx
    ctx = with_overrides(ctx, static, intent, PARAMS)
    known = frozenset(n.name for n in static.nets)
    targets = _targets(intent, outer, known)
    if not targets:
        outer.not_applicable("no approved net class sets impedance_ohm or diff_impedance_ohm")
        return None
    rows = _fab_rows(ctx)
    mask_um = float(ctx.param("default_mask_um", PARAMS))
    default_mask = (
        imp.Coat(mm_to_nm(mask_um / 1000.0), round(float(ctx.param("default_mask_dk", PARAMS)) * 1000))
        if mask_um > 0
        else None
    )
    geoms = layer_geometry(static.stackup, default_mask)
    if geoms is None and not rows:
        outer.not_applicable("the board file has no stack-up and the fab profile has no width table")
        return None
    plane = rc.plane_nets(ctx, static)
    cm: CopperModel = (
        ctx.copper
        if isinstance(ctx.copper, CopperModel)
        else CopperModel(static, placement, routing, plane_nets=plane)
    )
    n_layers = len(cm.layers)
    min_cov = Fraction(str(float(ctx.param("min_ref_coverage", PARAMS))))
    all_nets = frozenset(n for t in targets for n in t.nets)
    by_net = _pieces(routing, all_nets)
    findings: list[_Finding] = []
    judged = 0
    noted: set[str] = set()
    sin = pp.sin_q30(ANGLE_TOL_MDEG)
    search = mm_to_nm(float(ctx.param("gap_search_mm", PARAMS)))
    fab_tol = as_map(ctx.fab.get("impedance")).get("tolerance_pct")

    def geometry(layer: str) -> tuple[LayerGeom, str] | None:
        if geoms is None:
            return None
        g = next((x for x in geoms if x.name == layer), None)
        li = cm.layer_of(layer)
        if g is None or li is None:
            return None
        qual, unk = rc.reference_layers(cm, li, min_cov, plane)
        kind = _section_kind(g, qual, n_layers)
        if kind is None:
            if layer not in noted:
                noted.add(layer)
                why = (
                    "a plane zone is hatched or unfilled"
                    if unk
                    else "no reference plane (or no stack-up data) beside it"
                )
                outer.unknown(f"{RULE_ID}:no_reference", f"{layer}: {why}; impedance not judged there")
            return None
        return g, kind

    def tolerance(t: _Target, net: str) -> tuple[float, Limit]:
        keys = [net_key(net)]
        base = ctx.limit_for("default_tol_pct", PARAMS, keys)
        if t.tol is not None:
            return t.tol, Limit("impedance_tol_pct", t.tol, "instance", f"net_classes/{t.entry}")
        if isinstance(fab_tol, (int, float)) and base.layer in ("default", "fab"):
            return float(fab_tol), Limit("default_tol_pct", float(fab_tol), "fab")
        return float(base.value), base

    for t in targets:
        # ---- single-ended width check and neck-down on every net of the class
        for net in t.nets:
            pcs = by_net.get(net, [])
            if not pcs:
                continue
            keys = [net_key(net)]
            min_run = mm_to_nm(float(ctx.limit_for("min_run_mm", PARAMS, keys).value))
            neck_lim = ctx.limit_for("neck_max_mm", PARAMS, keys)
            ratio = float(ctx.limit_for("neck_ratio", PARAMS, keys).value)
            for layer in sorted({p.layer for p in pcs}):
                lp = [p for p in pcs if p.layer == layer]
                nominal = _weighted_mode([(p.width, p.length) for p in lp])
                widths: dict[int, list[_Piece]] = defaultdict(list)
                for p in lp:
                    widths[p.width].append(p)
                narrow = [p for p in lp if p.width < ratio * nominal]
                neck_len = sum(p.length for p in narrow)
                if narrow and neck_len > mm_to_nm(float(neck_lim.value)):
                    judged += 1
                    limit = mm_to_nm(float(neck_lim.value))
                    findings.append(
                        _Finding(
                            "neck",
                            f"{net}|{layer}|neck",
                            net,
                            (net,),
                            layer,
                            _longest_mid(narrow),
                            neck_len,
                            limit,
                            "mm",
                            1.0 + (neck_len - limit) / max(limit, 1),
                            neck_lim,
                            {
                                "nominal_mm": nm_to_mm(nominal),
                                "narrowest_mm": nm_to_mm(min(p.width for p in narrow)),
                                "layer": layer,
                            },
                        )
                    )
                elif narrow:
                    judged += 1
                if t.z0 is None:
                    continue
                geo = geometry(layer)
                tol, tol_ref = tolerance(t, net)
                row = _row_for(rows, layer, t.z0, None, None)
                for w in sorted(widths):
                    run = sum(p.length for p in widths[w])
                    if run < min_run or w < ratio * nominal:
                        continue
                    if row is not None:
                        want = mm_to_nm(float(row["width_mm"]))
                        wtol = float(ctx.limit_for("width_tol_pct", PARAMS, keys).value)
                        judged += 1
                        dev = abs(w - want) / want
                        if dev * 100 > wtol:
                            findings.append(
                                _Finding(
                                    "width",
                                    f"{net}|{layer}|{w}",
                                    net,
                                    (net,),
                                    layer,
                                    _longest_mid(widths[w]),
                                    round(dev * 1e6),
                                    round(wtol * 1e4),
                                    "ratio",
                                    dev * 100 / max(wtol, 1e-9),
                                    tol_ref,
                                    {
                                        "source": "fab_width_table",
                                        "width_mm": nm_to_mm(w),
                                        "want_mm": nm_to_mm(want),
                                        "target_ohm": t.z0,
                                        "layer": layer,
                                        "accuracy_pct": 0.0,
                                    },
                                )
                            )
                        continue
                    if geo is None:
                        continue
                    g, kind = geo
                    z = _z_single(g, kind, w)
                    dev = (z.z0_mohm - t.z0 * 1000) / (t.z0 * 1000)
                    judged += 1
                    if abs(dev) * 100 > tol:
                        want_w = imp.width_for(
                            round(t.z0 * 1000), lambda x, g=g, kind=kind: _z_single(g, kind, x)
                        )
                        findings.append(
                            _Finding(
                                "width",
                                f"{net}|{layer}|{w}",
                                net,
                                (net,),
                                layer,
                                _longest_mid(widths[w]),
                                round(abs(dev) * 1e6),
                                round(tol * 1e4),
                                "ratio",
                                abs(dev) * 100 / max(tol, 1e-9),
                                tol_ref,
                                {
                                    "source": "closed_form",
                                    "width_mm": nm_to_mm(w),
                                    "z_ohm": z.z0_ohm,
                                    "target_ohm": t.z0,
                                    "want_mm": 0.0 if want_w is None else nm_to_mm(want_w),
                                    "layer": layer,
                                    "accuracy_pct": z.accuracy_pct,
                                    "model": z.model,
                                    "sign": "high" if dev > 0 else "low",
                                    **_mask_extra(g),
                                },
                            )
                        )
        # ---- differential pairs
        if t.zdiff is None:
            continue
        for p, n in t.pairs:
            pp_, pn_ = by_net.get(p, []), by_net.get(n, [])
            keys = [net_key(p), net_key(n)]
            min_run = mm_to_nm(float(ctx.limit_for("min_run_mm", PARAMS, keys).value))
            tol, tol_ref = tolerance(t, p)
            for layer in sorted({q.layer for q in pp_} & {q.layer for q in pn_}):
                lp = [q for q in pp_ if q.layer == layer]
                ln_ = [q for q in pn_ if q.layer == layer]
                li = cm.layer_of(layer)
                if li is None:
                    continue

                def route(ps: Sequence[_Piece], li: int = li) -> pp.Route:
                    pieces = tuple(pp.Piece(q.a, q.b, li, q.width, q.length, 0, q.uuid) for q in ps)
                    return pp.Route(pieces, sum(q.length for q in ps), 0, ())

                gaps = pp.parallel_gaps(route(lp), route(ln_), sin, search)
                coupled = sum(w for _, w in gaps)
                if coupled < min_run:
                    continue
                gap = pp.weighted_median(gaps)
                assert gap is not None
                w = _weighted_mode([(q.width, q.length) for q in lp + ln_])
                if gap <= 0:
                    continue
                row = _row_for(rows, layer, None, t.zdiff, nm_to_mm(gap))
                at = _longest_mid(lp)
                if row is not None:
                    want = mm_to_nm(float(row["width_mm"]))
                    wtol = float(ctx.limit_for("width_tol_pct", PARAMS, keys).value)
                    judged += 1
                    dev = abs(w - want) / want
                    if dev * 100 > wtol:
                        findings.append(
                            _Finding(
                                "pair",
                                f"{p}/{n}|{layer}",
                                p,
                                (p, n),
                                layer,
                                at,
                                round(dev * 1e6),
                                round(wtol * 1e4),
                                "ratio",
                                dev * 100 / max(wtol, 1e-9),
                                tol_ref,
                                {
                                    "source": "fab_width_table",
                                    "width_mm": nm_to_mm(w),
                                    "want_mm": nm_to_mm(want),
                                    "gap_mm": nm_to_mm(gap),
                                    "target_ohm": t.zdiff,
                                    "layer": layer,
                                    "pair": f"{p}/{n}",
                                    "accuracy_pct": 0.0,
                                },
                            )
                        )
                    continue
                geo = geometry(layer)
                if geo is None:
                    continue
                g, kind = geo
                z = _z_pair(g, kind, w, gap)
                dev = (z.z0_mohm - t.zdiff * 1000) / (t.zdiff * 1000)
                judged += 1
                if abs(dev) * 100 > tol:
                    want_w = imp.width_for(
                        round(t.zdiff * 1000), lambda x, g=g, kind=kind, gap=gap: _z_pair(g, kind, x, gap)
                    )
                    findings.append(
                        _Finding(
                            "pair",
                            f"{p}/{n}|{layer}",
                            p,
                            (p, n),
                            layer,
                            at,
                            round(abs(dev) * 1e6),
                            round(tol * 1e4),
                            "ratio",
                            abs(dev) * 100 / max(tol, 1e-9),
                            tol_ref,
                            {
                                "source": "closed_form",
                                "width_mm": nm_to_mm(w),
                                "gap_mm": nm_to_mm(gap),
                                "z_ohm": z.z0_ohm,
                                "want_mm": 0.0 if want_w is None else nm_to_mm(want_w),
                                "target_ohm": t.zdiff,
                                "layer": layer,
                                "pair": f"{p}/{n}",
                                "accuracy_pct": z.accuracy_pct,
                                "model": z.model,
                                "sign": "high" if dev > 0 else "low",
                                **_mask_extra(g),
                            },
                        )
                    )
    findings.sort(key=lambda f: (f.net, f.layer, f.key))
    return _Analysis(tuple(findings), judged)


def _mask_text(x: Mapping[str, Any]) -> str:
    if x.get("mask", "none") == "none":
        return ", bare copper"
    return f", solder mask {x['mask_um']:g} um er {x['mask_dk']:g} from {x['mask']}"


class Impedance(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks", "zones"})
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
        return [
            Violation(
                RULE_ID,
                (),
                (),
                f.key,
                f.measured,
                f.limit,
                "ratio" if f.unit == "ratio" else "mm",
                f.at,
                cost=f.cost,
                nets=f.nets,
                limit_ref=f.limit_ref,
                extra={"check": f.check, **f.extra},
            )
            for f in found.findings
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
        found = _analyse(static, placement, routing, intent, ctx)
        return (0, 0) if found is None else (found.judged, len(found.findings))

    def hint(self, v: Violation) -> str:
        x = v.extra
        layer = str(x.get("layer"))
        if x["check"] == "neck":
            return (
                f"{v.nets[0]} on {layer} is narrower than {x['nominal_mm']:.3f} mm for "
                f"{nm_to_mm(v.measured):.1f} mm "
                f"(narrowest {x['narrowest_mm']:.3f} mm, limit {nm_to_mm(v.limit or 0):.1f} mm): "
                f"keep the neck-down "
                f"short and return to the nominal width."
            )
        who = f"pair {x['pair']}" if x["check"] == "pair" else v.nets[0]
        if x["source"] == "fab_width_table":
            return (
                f"{who} on {layer} is {x['width_mm']:.3f} mm wide; the fab width table gives "
                f"{x['want_mm']:.3f} mm "
                f"for {x['target_ohm']:g} ohm."
            )
        gap = f" at gap {x['gap_mm']:.3f} mm" if x["check"] == "pair" else ""
        return (
            f"{who} on {layer}: {x['width_mm']:.3f} mm gives {x['z_ohm']:.1f} ohm{gap} against "
            f"{x['target_ohm']:g} ohm "
            f"(closed form{_mask_text(x)}, accuracy about {x['accuracy_pct']:g} %); a width of "
            f"{x.get('want_mm', 0.0):.3f} mm "
            f"hits the target."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        x = v.extra
        if x["check"] == "neck":
            return [FixAction("reroute_hint", {"net": v.nets[0], "change": "neck"})]
        want = float(x.get("want_mm", 0.0))
        if want <= 0.0:
            return [FixAction("reroute_hint", {"net": v.nets[0], "change": "width"})]
        return [FixAction("widen_track", {"net": v.nets[0], "width_mm": want, "layer": str(x["layer"])})]


REGISTRY.register(Impedance())
