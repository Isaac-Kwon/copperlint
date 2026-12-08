# ruff: noqa: E501
"""Known-defect generators for the interface rules (IMPEDANCE, ACCAP-POS, ACCAP-SYM, ESD-FIRST unprotected,
ESD-RETURN, ESD-CAP).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file), names the rule that
must fire, and sweeps the magnitude (1.1x, 2x, 5x the limit, plus a 0.9x control that must stay quiet).

* ``imp_width``: every track of a classed net (or pair) on one layer is scaled to a width at which the closed form
  is off target by 1.1x, 2x, 5x the class tolerance; the width is found by running the rule itself (IMPEDANCE).
* ``accap_far``: one AC-coupling capacitor of a differential link is moved until it is 1.1x, 2x, 5x the distance
  limit from the ends of its net (ACCAP-POS).
* ``accap_asym``: one capacitor of a link is moved until the two capacitor distances differ by 1.1x, 2x, 5x the
  asymmetry limit (ACCAP-SYM).
* ``accap_rotate``: one capacitor of a link is rotated by 1.1x, 2x, 5x the orientation tolerance (ACCAP-SYM).
* ``esd_unprotected``: the protection part of a connector line loses its pads' nets (the part is disconnected)
  and an approved per-net ``check_unprotected`` value names the line external; one magnitude (ESD-FIRST).
* ``esd_return_far``: the ground vias around a protection part's ground pad are pushed out until the nearest is
  1.1x, 2x, 5x the via distance limit away (ESD-RETURN).
* ``esd_cap_over``: the protection part gets a capacitance field 1.1x, 2x, 5x a stated line budget (ESD-CAP).

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any, Final

from copperlint.core.geometry import point_to_board, through_board
from copperlint.core.model import Via
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _accap as ac
from copperlint.rules.builtin import _esd_lines as lines
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin import esd_return as er
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin.impedance import Impedance
from copperlint.tools import defects as D
from copperlint.tools.defects_m2 import (
    copper_of,
    labels,
    pick,
    ref_unique,
    skips,
    with_entries,
)

Result = D.Result
Skip = D.Skip
PROBE_TOL_PCT: Final = 0.0001


def _rctx(ctx: D.BoardCtx, rule: str, **params: Any) -> RuleContext:
    return RuleContext(rule, 1.0, {}, facts=ctx.facts, params=dict(params))


# --------------------------------------------------------------------------- IMPEDANCE


def _probe_intent(intent: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {k: v for k, v in intent.items()}
    out["net_classes"] = [
        {**e, "impedance_tol_pct": PROBE_TOL_PCT}
        if (e.get("impedance_ohm") or e.get("diff_impedance_ohm"))
        else e
        for e in intent.get("net_classes") or []
    ]
    return out


def _class_tol(ctx: D.BoardCtx, nets: tuple[str, ...]) -> float:
    for e in approved(ctx.intent, "net_classes"):
        if set(nets) & {str(n) for n in e.get("nets", ())} and e.get("impedance_tol_pct") is not None:
            return float(e["impedance_tol_pct"])
    return float(ctx.limits.get("IMPEDANCE", "default_tol_pct", 10.0))


def _signed_dev(
    ctx: D.BoardCtx, routing: Any, nets: tuple[str, ...], layer: str, probe: Mapping[str, Any]
) -> float:
    """Signed deviation of the closed-form impedance from the target (fraction); 0 when the rule reports none."""
    vs = Impedance().violations(ctx.static, ctx.placement, routing, probe, _rctx(ctx, "IMPEDANCE"))
    for v in vs:
        if (
            v.extra.get("layer") == layer
            and set(nets) <= set(v.nets)
            and v.extra.get("check") in ("width", "pair")
        ):
            return (v.measured / 1e6) * (1.0 if v.extra.get("sign") == "high" else -1.0)
    return 0.0


def gen_imp_width(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "imp_width"
    if not any(
        e.get("impedance_ohm") or e.get("diff_impedance_ohm") for e in approved(ctx.intent, "net_classes")
    ):
        return skips(kind, variant, "the board's intent has no net class with an impedance target")
    probe = _probe_intent(ctx.intent)
    base = Impedance().violations(ctx.static, ctx.placement, ctx.routing, probe, _rctx(ctx, "IMPEDANCE"))
    base_nets = {n for v in ctx.baseline["violations"] if v["rule"] == "IMPEDANCE" for n in v.get("nets", ())}
    cands: list[tuple[tuple[str, ...], str, float, float]] = []
    for v in base:
        if v.extra.get("source") != "closed_form" or v.extra.get("check") not in ("width", "pair"):
            continue
        nets = tuple(v.extra["pair"].split("/")) if v.extra["check"] == "pair" else tuple(v.nets[:1])
        tol = _class_tol(ctx, nets)
        dev0 = (v.measured / 1e6) * (1.0 if v.extra.get("sign") == "high" else -1.0)
        if abs(dev0) * 100 > tol or base_nets & set(nets):
            continue
        layer = str(v.extra["layer"])
        if any(a.net in nets and a.layer == layer for a in ctx.routing.arcs):
            continue
        cands.append((nets, layer, tol, dev0))
    cands.sort()
    cand = pick(ctx, kind, cands[:30], variant)
    if cand is None:
        return skips(
            kind, variant, "no classed net or pair on a layer with a computed impedance within tolerance"
        )
    nets, layer, tol, dev0 = cand
    idx = [i for i, t in enumerate(ctx.routing.tracks) if t.net in nets and t.layer == layer]

    def scaled(k: float) -> Any:
        tr = list(ctx.routing.tracks)
        for i in idx:
            tr[i] = replace(tr[i], width=max(1000, round(ctx.routing.tracks[i].width * k)))
        return replace(ctx.routing, tracks=tuple(tr))

    def g(k: float) -> float:
        return _signed_dev(ctx, scaled(k), nets, layer, probe)

    out: list[Result] = []
    for label, f in labels():
        want = f * tol / 100.0
        lo, hi = 0.15, 1.0  # narrower lines raise the impedance: g falls as k grows
        if g(lo) < want:
            lo, hi, want = 1.0, 6.0, -want  # try the wide side
            if g(hi) > want:
                out.append(Skip(kind, variant, label, "no width reaches the deviation"))
                continue
        for _ in range(14):
            mid = (lo + hi) / 2
            if g(mid) > want:
                lo = mid
            else:
                hi = mid
        k = (lo + hi) / 2
        got = abs(g(k))
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "IMPEDANCE", "SOFT", (), (), round(got * 1e6), round(tol * 1e4), "ratio",
                routing=scaled(k), nets=tuple(nets[:1]) if len(nets) == 1 else nets,
                note=f"widths of {'/'.join(nets)} on {layer} scaled by {k:.3f}, impedance {got * 100:.1f} % off target",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- ACCAP


def _links(ctx: D.BoardCtx) -> list[ac.Link]:
    return ac.find_links(ctx.static, ctx.intent, _rctx(ctx, "ACCAP-POS"))


def _leg_groups(ctx: D.BoardCtx, leg: ac.Leg) -> list[Mapping[int, list[tuple[int, int]]]]:
    pts = [point_to_board(ctx.static.footprints[r].pads[p].at, *ctx.pose(r)) for r, p in leg.ends]
    return [{leg.near_pad: pts, leg.far_pad: pts}]


def _leg_dist(ctx: D.BoardCtx, leg: ac.Leg, placement: Any = None) -> int | None:
    """The capacitor's distance to its nearest end, measured as ACCAP-POS and ACCAP-SYM do."""
    if not leg.ends:
        return None
    pl = placement if placement is not None else ctx.placement

    def pose(r: int) -> Any:
        return (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r]))

    fps = ctx.static.footprints
    thick = ctx.static.stackup.board_thickness
    cp = pose(leg.cap)
    best: int | None = None
    for pad in (leg.near_pad, leg.far_pad):
        a = px.pad_centre(fps[leg.cap], pad, cp)
        for r, p in leg.ends:
            ep = pose(r)
            d = through_board(a, cp[3], px.pad_centre(fps[r], p, ep), ep[3], thick)
            if best is None or d < best:
                best = d
    return best


def _move_cap(
    ctx: D.BoardCtx, kind: str, variant: int, leg: ac.Leg, distance: int
) -> tuple[Mapping[int, Any], int, list[str]] | None:
    return D._place_at_distance(
        ctx, [leg.cap], leg.cap, _leg_groups(ctx, leg), distance, ctx.rng(kind, variant)
    )


def gen_accap_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "accap_far"
    limit = ctx.limits.mm("ACCAP-POS", "max_dist_mm") or 0
    if not limit:
        return skips(kind, variant, "distance limit is 0")
    base = ctx.base_refs("ACCAP-POS")
    cands: list[tuple[str, str, ac.Leg]] = []
    for link in _links(ctx):
        for leg in (*link.legs_p, *link.legs_n):
            fp = ctx.static.footprints[leg.cap]
            d = _leg_dist(ctx, leg)
            if (
                d is None
                or d > limit
                or fp.ref in base
                or ctx.placement.locked[leg.cap]
                or not ref_unique(ctx, fp.ref)
            ):
                continue
            cands.append((link.key, leg.net, leg))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(
            kind, variant, "no AC-coupling capacitor of a differential link with ends and a clean distance"
        )
    _, net, leg = cand
    fp = ctx.static.footprints[leg.cap]
    out: list[Result] = []
    for label, f in labels():
        got = _move_cap(ctx, kind, variant, leg, round(limit * f))
        if got is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, _dm, names = got
        dm = _leg_dist(ctx, leg, D._apply(ctx.placement, moves)) or _dm
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "ACCAP-POS", "SOFT", (fp.ref,), (fp.ref,), dm, limit, "mm",
                placement=D._apply(ctx.placement, moves), side_effects=D._effects(names), nets=(net,), hint_has="from",
                note=f"{fp.ref} of {net} moved {nm_to_mm(dm):g} mm from its ends",
            )
        )  # fmt: skip
    return out


def _sym_pairs(ctx: D.BoardCtx) -> list[tuple[ac.Link, ac.Leg, ac.Leg]]:
    out: list[tuple[ac.Link, ac.Leg, ac.Leg]] = []
    for link in _links(ctx):
        if len(link.legs_p) == 1 and len(link.legs_n) == 1:
            out.append((link, link.legs_p[0], link.legs_n[0]))
    return out


def gen_accap_asym(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "accap_asym"
    limit = ctx.limits.mm("ACCAP-SYM", "max_asym_mm") or 0
    if not limit:
        return skips(kind, variant, "asymmetry limit is 0")
    base = ctx.base_refs("ACCAP-SYM")
    cands: list[tuple[str, ac.Leg, int, ac.Leg]] = []
    for link, lp, ln in _sym_pairs(ctx):
        dp, dn = _leg_dist(ctx, lp), _leg_dist(ctx, ln)
        if dp is None or dn is None or abs(dp - dn) > limit:
            continue
        for mover, other, d_other in ((lp, ln, dn), (ln, lp, dp)):
            fp = ctx.static.footprints[mover.cap]
            if fp.ref in base or ctx.static.footprints[other.cap].ref in base:
                continue
            if ctx.placement.locked[mover.cap] or not ref_unique(ctx, fp.ref):
                continue
            cands.append((link.key, mover, d_other, other))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no link with one capacitor per net, ends and a symmetric start")
    _, mover, d_other, other = cand
    fp, ofp = ctx.static.footprints[mover.cap], ctx.static.footprints[other.cap]
    out: list[Result] = []
    for label, f in labels():
        want = d_other + round(limit * f)
        got = _move_cap(ctx, kind, variant, mover, want)
        if got is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, _dm, names = got
        dm = _leg_dist(ctx, mover, D._apply(ctx.placement, moves)) or _dm
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "ACCAP-SYM", "SOFT", (fp.ref, ofp.ref), (fp.ref,), dm - d_other, limit, "mm",
                placement=D._apply(ctx.placement, moves), side_effects=D._effects(names), hint_has="differing",
                note=f"{fp.ref} moved so that the two capacitor distances differ by {nm_to_mm(dm - d_other):g} mm",
            )
        )  # fmt: skip
    return out


def gen_accap_rotate(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "accap_rotate"
    tol_deg = float(ctx.limits.get("ACCAP-SYM", "orient_tol_deg", 5.0))
    if not tol_deg or not ctx.limits.get("ACCAP-SYM", "check_orientation", 1):
        return skips(kind, variant, "orientation check is off")
    base = ctx.base_refs("ACCAP-SYM")
    cands: list[tuple[str, ac.Leg, ac.Leg]] = []
    for link, lp, ln in _sym_pairs(ctx):
        if (
            ctx.pose(lp.cap)[2] % 180_000 != ctx.pose(ln.cap)[2] % 180_000
            or ctx.pose(lp.cap)[3] != ctx.pose(ln.cap)[3]
        ):
            continue
        for mover, other in ((lp, ln), (ln, lp)):
            fp = ctx.static.footprints[mover.cap]
            if fp.ref in base or ctx.static.footprints[other.cap].ref in base:
                continue
            if ctx.placement.locked[mover.cap] or not ref_unique(ctx, fp.ref):
                continue
            cands.append((link.key, mover, other))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no link with one capacitor per net in the same orientation")
    _, mover, other = cand
    fp, ofp = ctx.static.footprints[mover.cap], ctx.static.footprints[other.cap]
    x, y, rot, side = ctx.pose(mover.cap)
    out: list[Result] = []
    for label, f in labels():
        delta = round(tol_deg * 1000 * f)
        moves = {mover.cap: (x, y, (rot + delta) % 360_000, side)}
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "ACCAP-SYM", "SOFT", (fp.ref, ofp.ref), (fp.ref,), delta, round(tol_deg * 1000), "deg",
                placement=D._apply(ctx.placement, moves), hint_has="different orientations",
                note=f"{fp.ref} rotated by {delta / 1000:g} degrees",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- ESD


def _protected_lines(ctx: D.BoardCtx) -> list[tuple[int, int, int, str]]:
    """``(connector row, connector pad, protection row, net)`` of lines whose net has exactly one connector pad
    and one protection part with a single pad on it."""
    sc = lines.scope(ctx.static, ctx.intent, _rctx(ctx, "ESD-FIRST"))
    out: list[tuple[int, int, int, str]] = []
    for k in sc.connectors:
        for kp, pad in enumerate(ctx.static.footprints[k].pads):
            net = pad.net
            if (
                net is None
                or sc.kind(net) != "signal"
                or sum(1 for q in ctx.static.footprints[k].pads if q.net == net) != 1
            ):
                continue
            ts = [
                t
                for t in sc.protection
                if t != k and any(p.net == net for p in ctx.static.footprints[t].pads)
            ]
            if len(ts) != 1 or sum(1 for p in ctx.static.footprints[ts[0]].pads if p.net == net) != 1:
                continue
            others = [
                r
                for r, f in enumerate(ctx.static.footprints)
                if r not in (k, ts[0]) and any(p.net == net for p in f.pads)
            ]
            if len(others) < 1:
                continue
            out.append((k, kp, ts[0], net))
    return out


def gen_esd_unprotected(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "esd_unprotected"
    base = ctx.base_refs("ESD-FIRST")
    cands = [
        c for c in _protected_lines(ctx)
        if ctx.static.footprints[c[0]].ref not in base and ref_unique(ctx, ctx.static.footprints[c[0]].ref)
        and ref_unique(ctx, ctx.static.footprints[c[2]].ref)
    ]  # fmt: skip
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no connector line with one protection part", ["removed"])
    k, _kp, t, net = cand
    kfp, tfp = ctx.static.footprints[k], ctx.static.footprints[t]
    entry = {
        "id": f"unprot_{variant}", "rule": "ESD-FIRST", "param": "check_unprotected", "value": True,
        "on": {"net": net}, "note": "defect generator",
    }  # fmt: skip
    intent = with_entries(ctx, "limits", [entry])
    fps = list(ctx.static.footprints)
    fps[t] = replace(tfp, pads=tuple(replace(p, net=None) if p.net == net else p for p in tfp.pads))
    static = replace(ctx.static, footprints=tuple(fps))
    return [
        D._base_defect(
            ctx, kind, variant, "removed", None, "ESD-FIRST", "SOFT", (kfp.ref,), (tfp.ref,), None, None, "count",
            static=static, intent=intent, reference_intent=intent, nets=(net,), hint_has="no protection device",
            note=f"{tfp.ref} disconnected from {net} on connector {kfp.ref}",
        )
    ]  # fmt: skip


def _protection_rows(ctx: D.BoardCtx) -> lines.Scope:
    return lines.scope(ctx.static, ctx.intent, _rctx(ctx, "ESD-RETURN"))


def _on_connector_line(ctx: D.BoardCtx, sc: lines.Scope, row: int) -> bool:
    """A protection part shares a signal net with a connector pad (the rule judges only those)."""
    fp = ctx.static.footprints[row]
    nets = {p.net for p in fp.pads if p.net is not None and sc.kind(p.net) not in lines.NON_SIGNAL}
    return any(q.net in nets for c in sc.connectors if c != row for q in ctx.static.footprints[c].pads)


def gen_esd_return_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "esd_return_far"
    limit = ctx.limits.mm("ESD-RETURN", "max_via_mm") or 0
    if not limit:
        return skips(kind, variant, "via distance limit is 0")
    sc = _protection_rows(ctx)
    model = copper_of(ctx)
    base = ctx.base_refs("ESD-RETURN")
    search = mm_to_nm(float(ctx.limits.get("ESD-RETURN", "via_search_mm", 2.0)))
    cands: list[tuple[int, int, str, list[tuple[int, int]]]] = []
    for t in sc.protection:
        fp = ctx.static.footprints[t]
        if fp.ref in base or not ref_unique(ctx, fp.ref):
            continue
        if not _on_connector_line(ctx, sc, t):
            continue
        for pi, pad in enumerate(fp.pads):
            if (
                pad.net is None
                or sc.kind(pad.net) != "ground"
                or sum(1 for q in fp.pads if q.net == pad.net) != 1
            ):
                continue
            centre = model.pad(er.PadRef(t, pi)).center
            vias = [(D._dist(centre, ctx.routing.vias[i].at), i) for i in model.net_vias(pad.net)]
            near = sorted((d, i) for d, i in vias if 0 < d <= 8 * search)
            if near and near[0][0] <= limit and not er._on_pour(model, er.PadRef(t, pi), pad.net):  # pyright: ignore[reportPrivateUsage]
                cands.append((t, pi, pad.net, near))
    cand = pick(ctx, kind, cands[:40], variant)
    if cand is None:
        return skips(kind, variant, "no protection part with a ground via beside its ground pad")
    t, pi, net, near = cand
    fp = ctx.static.footprints[t]
    centre = model.pad(er.PadRef(t, pi)).center
    d0 = near[0][0]
    out: list[Result] = []
    for label, f in labels():
        dist = round(limit * f)
        vias = list(ctx.routing.vias)
        for _d, i in near:
            v: Via = vias[i]
            k = dist / d0
            vias[i] = replace(
                v,
                at=(
                    round(centre[0] + (v.at[0] - centre[0]) * k),
                    round(centre[1] + (v.at[1] - centre[1]) * k),
                ),
            )
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "ESD-RETURN", "SOFT", (fp.ref,), (), dist, limit, "mm",
                routing=replace(ctx.routing, vias=tuple(vias)), nets=(net,), hint_has="via",
                note=f"{len(near)} {net} via(s) near {fp.ref} pad {fp.pads[pi].number} pushed out, the nearest to {nm_to_mm(dist):g} mm",
            )
        )  # fmt: skip
    return out


def gen_esd_cap_over(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "esd_cap_over"
    sc = _protection_rows(ctx)
    base = ctx.base_refs("ESD-CAP")
    cands: list[tuple[int, str]] = []
    for t in sc.protection:
        fp = ctx.static.footprints[t]
        if fp.ref in base or not ref_unique(ctx, fp.ref):
            continue
        sig = sorted({p.net for p in fp.pads if p.net is not None and sc.kind(p.net) not in lines.NON_SIGNAL})
        if len(sig) == 1:
            cands.append((t, sig[0]))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no protection part on a single signal net")
    t, net = cand
    fp = ctx.static.footprints[t]
    budget = 1.0
    entry = {
        "id": f"escap_{variant}", "rule": "ESD-CAP", "param": "max_cap_pf", "value": budget,
        "on": {"net": net}, "note": "defect generator",
    }  # fmt: skip
    intent = with_entries(ctx, "limits", [entry])
    out: list[Result] = []
    for label, f in labels():
        fields = tuple(
            sorted([(k, v) for k, v in fp.fields if k != "Cap_pF"] + [("Cap_pF", f"{budget * f:g}")])
        )
        fps = list(ctx.static.footprints)
        fps[t] = replace(fp, fields=fields)
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "ESD-CAP", "SOFT", (fp.ref,), (), round(f * 1e6), 1_000_000, "ratio",
                static=replace(ctx.static, footprints=tuple(fps)), intent=intent, reference_intent=intent, nets=(net,),
                note=f"{fp.ref} on {net}: {budget * f:g} pF against a budget of {budget:g} pF",
            )
        )  # fmt: skip
    return out


GENERATORS_INTERFACES: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "imp_width": gen_imp_width,
    "accap_far": gen_accap_far,
    "accap_asym": gen_accap_asym,
    "accap_rotate": gen_accap_rotate,
    "esd_unprotected": gen_esd_unprotected,
    "esd_return_far": gen_esd_return_far,
    "esd_cap_over": gen_esd_cap_over,
}

RULE_OF_KIND_INTERFACES: Final[Mapping[str, str]] = {
    "imp_width": "IMPEDANCE",
    "accap_far": "ACCAP-POS",
    "accap_asym": "ACCAP-SYM",
    "accap_rotate": "ACCAP-SYM",
    "esd_unprotected": "ESD-FIRST",
    "esd_return_far": "ESD-RETURN",
    "esd_cap_over": "ESD-CAP",
}
