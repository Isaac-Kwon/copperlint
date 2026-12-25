# ruff: noqa: E501
"""Known-defect generators for the routing-stage rules and the later placement rules (second wave).

Same contract as ``defects``: a generator edits a copy of the in-memory model (placement, routing, intent;
never a file), labels the defect with the rule that must fire, and sweeps the magnitude against the rule's
resolved limit (1.1x, 2x, 5x, plus a 0.9x control that must stay quiet). Where a rule needs intent, an
approved entry is added in memory. Generators for copper edits verify on the edited model that the defect
exists as intended (the target route does not bypass the edit, the new copper does not short into another
branch); a failed precondition is a skip with its reason, never a silent miss.

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from fractions import Fraction
from typing import Any, Final

import numpy as np

from copperlint.copper import CopperModel, PadRef
from copperlint.core.geometry import (
    outside_distance,
    pad_abs_angle,
    pad_box_on_board,
    pad_polygon_on_board,
    point_to_board,
)
from copperlint.core.model import (
    FilledPolygon,
    Footprint,
    Pad,
    PadKind,
    PadShape,
    Polygon,
    Routing,
    Track,
    Via,
    ViaKind,
    Zone,
)
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.pipeline import default_ruleset
from copperlint.rules.builtin import _esd_parts as esd_parts
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._ipc_width import dec, ipc2221_width_nm
from copperlint.rules.builtin.via_in_pad import exposed_pads
from copperlint.tools import defects as D

Result = D.Result
Skip = D.Skip

CONTROL: Final = f"{D.CONTROL_FACTOR:g}x{D.CONTROL_SUFFIX}"
"""Label of the quiet magnitude (the harness reads the suffix ``control``)."""
FACTORS: Final = (D.CONTROL_FACTOR, *D.SWEEP_FACTORS)


# --------------------------------------------------------------------------- shared helpers


def copper_of(ctx: D.BoardCtx) -> CopperModel:
    """The copper model of the unmodified board (built once per board)."""
    model = getattr(ctx, "_copper_model", None)
    if model is None:
        model = CopperModel(ctx.static, ctx.placement, ctx.routing, plane_nets=plane_nets(ctx))
        object.__setattr__(ctx, "_copper_model", model)
    return model


def plane_nets(ctx: D.BoardCtx) -> frozenset[str]:
    """Plane nets as the rules see them (the facts decide; the static flag is the fallback)."""
    nets = ctx.facts.get("nets")
    if isinstance(nets, list) and nets:
        return frozenset(str(n["name"]) for n in nets if n.get("plane_net"))
    return frozenset(n.name for n in ctx.static.nets if n.plane_net)


def labels(factors: Sequence[float] = FACTORS) -> list[tuple[str, float]]:
    return [(CONTROL if f == D.CONTROL_FACTOR else f"{f:g}x", f) for f in factors]


def skips(kind: str, variant: int, why: str, names: Sequence[str] | None = None) -> list[Result]:
    return [Skip(kind, variant, n, why) for n in (names if names is not None else [n for n, _ in labels()])]


def with_entries(ctx: D.BoardCtx, section: str, entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The intent with approved entries appended to ``section`` (in memory only)."""
    intent: dict[str, Any] = {k: v for k, v in ctx.intent.items()}
    intent[section] = [*(intent.get(section) or []), *({**_entry_base(), **e} for e in entries)]
    return intent


def _entry_base() -> dict[str, Any]:
    return {"provenance": {"by": "human", "evidence": "defect generator"}, "status": "approved"}


def pick(ctx: D.BoardCtx, kind: str, items: Sequence[Any], variant: int) -> Any | None:
    """Candidate for ``variant``: a seeded shuffle of ``items`` (variants differ, sweeps repeat)."""
    if not items:
        return None
    idx = D._pick(ctx.rng(kind, 0), list(range(len(items))), variant)
    return None if idx is None else items[idx]


def net_kind(ctx: D.BoardCtx, net: str) -> str:
    kinds = {n["name"]: n["kind"] for n in ctx.facts.get("nets", ())}
    return str(kinds.get(net, "signal"))


def pin_token(fp: Footprint, pad_index: int) -> str | None:
    """``<ref>.<pad number>`` when the number names exactly one pad of the part."""
    num = fp.pads[pad_index].number
    if not num or sum(1 for p in fp.pads if p.number == num) != 1:
        return None
    if sum(1 for q in (fp,) if q.ref == fp.ref) != 1:
        return None
    return f"{fp.ref}.{num}"


def ref_unique(ctx: D.BoardCtx, ref: str) -> bool:
    return sum(1 for f in ctx.static.footprints if f.ref == ref) == 1


def new_uuid(kind: str, variant: int, k: int) -> str:
    return f"00000000-0000-4000-8000-{abs(hash((kind, variant, k))) % 10**12:012d}"


def stable_uuid(kind: str, variant: int, k: int) -> str:
    """A uuid-shaped id that is the same on every run (no ``hash`` of strings, which is salted)."""
    h = 0
    for ch in f"{kind}|{variant}|{k}":
        h = (h * 131 + ord(ch)) % 10**12
    return f"00000000-0000-4000-8000-{h:012d}"


def seg_len(a: tuple[int, int], b: tuple[int, int]) -> int:
    return math.isqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2)


def lerp(a: tuple[int, int], b: tuple[int, int], t: float) -> tuple[int, int]:
    return (round(a[0] + (b[0] - a[0]) * t), round(a[1] + (b[1] - a[1]) * t))


def unit_nm(a: tuple[int, int], b: tuple[int, int], length: int) -> tuple[int, int]:
    """The vector of ``length`` nm along a -> b."""
    d = seg_len(a, b)
    if d == 0:
        return (0, 0)
    return (round((b[0] - a[0]) * length / d), round((b[1] - a[1]) * length / d))


def perp_nm(a: tuple[int, int], b: tuple[int, int], length: int) -> tuple[int, int]:
    """The vector of ``length`` nm turned 90 degrees (left) from a -> b."""
    ux, uy = unit_nm(a, b, length)
    return (-uy, ux)


def outer_layers(ctx: D.BoardCtx) -> tuple[str, str]:
    cu = ctx.static.stackup.copper_layers or ("F.Cu", "B.Cu")
    return (cu[0], cu[-1])


def with_tracks(
    routing: Routing,
    *,
    replace_index: Mapping[int, Sequence[Track]] | None = None,
    add: Sequence[Track] = (),
    add_vias: Sequence[Via] = (),
) -> Routing:
    """A copy of ``routing``: tracks at the given indices replaced by sequences, new tracks and vias appended."""
    rep = replace_index or {}
    out: list[Track] = []
    for i, t in enumerate(routing.tracks):
        out.extend(rep[i] if i in rep else (t,))
    out.extend(add)
    return replace(routing, tracks=tuple(out), vias=(*routing.vias, *add_vias))


# --------------------------------------------------------------------------- VIA-IN-PAD


def _round_pad(pad: Pad) -> bool:
    return pad.shape in (PadShape.RECT, PadShape.ROUNDRECT, PadShape.OVAL, PadShape.CIRCLE)


def gen_via_in_pad(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Put a via into an SMD pad: the hole overlaps the pad edge by 0.05 mm, sits on the edge, or on the
    pad centre line at the pad middle. Control: the hole clears the pad edge by 0.05 mm."""
    kind = "via_in_pad"
    names = [CONTROL, "0.05mm", "edge", "centre"]
    policy = str(ctx.limits.get("VIA-IN-PAD", "policy", "fab"))
    if policy == "allowed":
        return skips(kind, variant, "policy allows via in pad", names)
    base = ctx.base_refs("VIA-IN-PAD")
    vias = ctx.routing.vias
    drills = sorted(v.drill for v in vias)
    sizes = sorted(v.size for v in vias)
    drill = drills[len(drills) // 2] if drills else mm_to_nm(0.3)
    size = sizes[len(sizes) // 2] if sizes else mm_to_nm(0.6)
    r = drill // 2
    first, last = outer_layers(ctx)
    cands: list[tuple[int, int]] = []
    for row, fp in enumerate(ctx.static.footprints):
        if fp.ref in base or not ref_unique(ctx, fp.ref):
            continue
        ex = exposed_pads(fp, float(ctx.limits.get("VIA-IN-PAD", "ep_area_factor", 4.0)))
        pose = ctx.pose(row)
        for i, pad in enumerate(fp.pads):
            if pad.kind is not PadKind.SMD or pad.net is None or i in ex or not _round_pad(pad):
                continue
            if min(pad.size) < drill + mm_to_nm(0.1):
                continue
            if pad_abs_angle(pad.angle, pose[2], pose[3]) % 90_000 != 0:
                continue
            if any(p.number == pad.number for j, p in enumerate(fp.pads) if j != i):
                continue
            cands.append((row, i))
    cands = [
        c for c in cands if net_kind(ctx, ctx.static.footprints[c[0]].pads[c[1]].net or "") != "ground"
    ] or cands
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no SMD pad that can hold a via hole", names)
    row, pi = cand
    fp = ctx.static.footprints[row]
    pad = fp.pads[pi]
    pose = ctx.pose(row)
    poly = pad_polygon_on_board(pad, *pose)
    xmax, xmin = int(poly.pts[:, 0].max()), int(poly.pts[:, 0].min())
    cx, cy = point_to_board(pad.at, *pose)
    half = (xmax - xmin) // 2
    out: list[Result] = []
    for label in names:
        if label == CONTROL:
            s, intended = -(r + mm_to_nm(0.05)), None
        elif label == "0.05mm":
            s, intended = mm_to_nm(0.05) - r, mm_to_nm(0.05)
        elif label == "edge":
            s, intended = 0, r
        else:
            s, intended = half, r + half
        if label == "0.05mm" and r <= mm_to_nm(0.05):
            out.append(Skip(kind, variant, label, "via hole too small for a 0.05 mm overlap"))
            continue
        via = Via(
            (xmax - s, cy),
            size,
            drill,
            (first, last),
            ViaKind.THROUGH,
            pad.net,
            stable_uuid(kind, variant, 1),
        )
        if _hits_other_pad(ctx, via, (row, pi)):
            out.append(Skip(kind, variant, label, "the via hole would also land in a neighbouring pad"))
            continue
        out.append(
            D._base_defect(
                ctx,
                kind,
                variant,
                label,
                None,
                "VIA-IN-PAD",
                "HARD",
                (fp.ref,),
                (fp.ref,),
                intended,
                0,
                "mm",
                routing=replace(ctx.routing, vias=(*ctx.routing.vias, via)),
                note=f"via of drill {nm_to_mm(drill):g} mm into {fp.ref}.{pad.number} (policy {policy})",
            )
        )
    return out


def _hits_other_pad(ctx: D.BoardCtx, via: Via, target: tuple[int, int]) -> bool:
    """The hole overlaps an SMD pad other than the target (any part, any net)."""
    from copperlint.rules.builtin.via_in_pad import _hole_overlap  # pyright: ignore[reportPrivateUsage]

    r = via.drill // 2 + 1
    for row, fp in enumerate(ctx.static.footprints):
        pose = ctx.pose(row)
        for i, pad in enumerate(fp.pads):
            if (row, i) == target or pad.kind is not PadKind.SMD:
                continue
            c = point_to_board(pad.at, *pose)
            if abs(c[0] - via.at[0]) > max(pad.size) + r or abs(c[1] - via.at[1]) > max(pad.size) + r:
                continue
            if _hole_overlap(via, pad_polygon_on_board(pad, *pose)) is not None:
                return True
    return False


# --------------------------------------------------------------------------- STUB


def _ids(model: CopperModel) -> dict[str, int]:
    return {model.track_id(i): i for i in range(len(model.routing.tracks))}


def gen_stub_branch(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Hang a dead-end branch off the middle of a trunk track of a high-speed net: 1.1x, 2x, 5x the
    branch limit (control 0.9x)."""
    kind = "stub_branch"
    limit = ctx.limits.mm("STUB", "max_branch_mm") or 0
    exempt = ctx.limits.mm("STUB", "pad_exempt_mm") or 0
    if not limit:
        return skips(kind, variant, "branch limit is 0")
    model = copper_of(ctx)
    base_nets = {n for v in ctx.baseline["violations"] if v["rule"] == "STUB" for n in v.get("nets", ())}
    cands: list[tuple[str, int, PadRef, PadRef]] = []
    for net in model.net_names:
        if net in base_nets or net_kind(ctx, net) != "signal":
            continue
        pads = model.net_pads(net)
        if len({p.fp for p in pads}) != 2 or len(pads) > 4:
            continue
        g = model.net(net)
        if not g.is_fully_routed():
            continue
        trunk = pp.diameter(g, pads)
        if trunk is None:
            continue
        ids = _ids(model)
        best = None
        for st in trunk.steps:
            if st.kind != "track" or st.item not in ids:
                continue
            if st.length >= 2 * (limit * 5 // 10 + exempt) and (best is None or st.length > best[0]):
                best = (st.length, ids[st.item])
        if best is not None and best[0] >= mm_to_nm(0.8):
            cands.append((net, best[1], trunk.src, trunk.dst))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no routed two-part net with a trunk track long enough")
    net, ti, _, _ = cand
    t = ctx.routing.tracks[ti]
    mid = lerp(t.start, t.end, 0.5)
    intent = with_entries(
        ctx, "net_classes", [{"id": f"stub_hs_{variant}", "nets": [net], "kind": "high_speed"}]
    )
    out: list[Result] = []
    verified: bool | None = None
    for label, f in labels():
        length = round(limit * f)
        end = None
        for sign in (1, -1):
            v = perp_nm(t.start, t.end, length)
            cand_end = (mid[0] + sign * v[0], mid[1] + sign * v[1])
            end = cand_end
            break
        assert end is not None
        branch = Track(mid, end, t.width, t.layer, net, stable_uuid(kind, variant, 1))
        routing = with_tracks(ctx.routing, add=(branch,))
        if verified is None and f == FACTORS[-1]:
            verified = _stub_ok(ctx, routing, net, length, limit)
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "STUB", "SOFT", (), (), seg_len(mid, end), limit, "mm",
                routing=routing, intent=intent, reference_intent=intent, nets=(net,),
                note=f"dead-end branch of {nm_to_mm(length):g} mm on {net}",
            )
        )  # fmt: skip
    if verified is False:
        return skips(kind, variant, "the branch end touches other copper of the net (a loop, not a stub)")
    return out


def _stub_ok(ctx: D.BoardCtx, routing: Routing, net: str, length: int, limit: int) -> bool:
    model = CopperModel(ctx.static, ctx.placement, routing)
    g = model.net(net)
    if not g.is_fully_routed():
        return False
    trunk = pp.diameter(g, model.net_pads(net))
    if trunk is None:
        return False
    return any(
        b.kind != "loop" and abs(b.length - length) <= max(5_000, length // 50) for b in g.branches(trunk)
    )


# --------------------------------------------------------------------------- CURRENT-WIDTH


def _required_nm(ctx: D.BoardCtx, model: CopperModel, layer: int, current: float) -> int:
    lim = ctx.limits
    dt = dec(float(lim.get("CURRENT-WIDTH", "delta_t_c", 10.0)))
    ext = layer in (0, len(model.layers) - 1) or bool(lim.get("CURRENT-WIDTH", "internal_as_external", False))
    k = dec(float(lim.get("CURRENT-WIDTH", "k_external" if ext else "k_internal", 0.048)))
    thk = (
        mm_to_nm(float(lim.get("CURRENT-WIDTH", "copper_um_default", 35.0)) / 1000)
        if model.copper_thickness_default
        else model.copper_thickness[layer]
    )
    return ipc2221_width_nm(dec(repr(current)), dt, thk, k)


def _current_for(ctx: D.BoardCtx, model: CopperModel, layer: int, width: int) -> float:
    """Current whose required width on ``layer`` is ``width`` (bisection on the monotone formula)."""
    lo, hi = 1e-6, 1e3
    for _ in range(80):
        mid = math.sqrt(lo * hi)
        if _required_nm(ctx, model, layer, mid) < width:
            lo = mid
        else:
            hi = mid
    return hi


def gen_neck_width(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Neck a track on the widest route between two pads to 1/5.5 of its width, then state a current
    whose IPC-2221 width is 1.1x, 2x, 5x the neck width (control 0.9x)."""
    kind = "neck_width"
    model = copper_of(ctx)
    base_refs = ctx.base_refs("CURRENT-WIDTH")
    ids = _ids(model)
    cands: list[tuple[str, PadRef, PadRef]] = []
    for net in model.net_names:
        if net_kind(ctx, net) in ("ground", "power") and len(model.net_islands(net)) > 0:
            continue
        pads = model.net_pads(net)
        fps = sorted({p.fp for p in pads})
        if len(fps) < 2 or len(pads) > 8 or not model.net_tracks(net):
            continue
        g = model.net(net)
        if not g.is_fully_routed():
            continue
        tr = pp.diameter(g, pads)
        if tr is None:
            continue
        a, b = ctx.static.footprints[tr.src.fp], ctx.static.footprints[tr.dst.fp]
        if a.ref in base_refs or b.ref in base_refs:
            continue
        if (
            pin_token(a, tr.src.pad)
            and pin_token(b, tr.dst.pad)
            and ref_unique(ctx, a.ref)
            and ref_unique(ctx, b.ref)
        ):
            cands.append((net, tr.src, tr.dst))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no routed net with two distinct parts and a track route")
    net, src, dst = cand
    g = model.net(net)
    wp = g.widest_path(src, dst)
    if wp is None:
        return skips(kind, variant, "no copper path between the two pads")
    tsteps = [s for s in wp.path.steps if s.kind == "track" and s.item in ids]
    if not tsteps:
        return skips(kind, variant, "the route has no plain track")
    longest = max(tsteps, key=lambda s: (s.length, s.item))
    if longest.length < mm_to_nm(0.6):
        return skips(kind, variant, "no track of 0.6 mm or more on the route")
    ti = ids[longest.item]
    t = ctx.routing.tracks[ti]
    neck_len = min(longest.length // 3, mm_to_nm(1.0))
    a_pt = lerp(t.start, t.end, 0.5 - neck_len / (2 * longest.length))
    b_pt = lerp(t.start, t.end, 0.5 + neck_len / (2 * longest.length))
    uu = stable_uuid(kind, variant, 1)
    wn = round(min(s.width for s in tsteps) / 5.5)
    chosen = None
    for _ in range(12):
        wn = max(wn, 20_000)
        pieces = (
            replace(t, end=a_pt),
            replace(t, start=a_pt, end=b_pt, width=wn, uuid=uu),
            replace(t, start=b_pt, uuid=stable_uuid(kind, variant, 2)),
        )
        # the other pieces must still carry the largest stated current (5x) at their layer
        i5 = _current_for(ctx, model, longest.layer, round(wn * FACTORS[-1]))
        if all(
            s.width >= _required_nm(ctx, model, s.layer, i5) for s in tsteps if s.item != longest.item
        ) and t.width >= _required_nm(ctx, model, longest.layer, i5):
            chosen = pieces
            break
        wn = round(wn * 0.8)
        if wn <= 20_000:
            break
    if chosen is None:
        return skips(kind, variant, "the rest of the route is too narrow to leave the neck as the only fault")
    routing = with_tracks(ctx.routing, replace_index={ti: chosen})
    after = CopperModel(ctx.static, ctx.placement, routing)
    ag = after.net(net)
    awp = ag.widest_path(src, dst)
    neck_id = after.track_id(next(i for i, tr in enumerate(routing.tracks) if tr.uuid == uu))
    if awp is None or not any(s.item == neck_id for s in awp.path.steps):
        return skips(kind, variant, "the widest route bypasses the neck")
    fa, fb = ctx.static.footprints[src.fp], ctx.static.footprints[dst.fp]
    out: list[Result] = []
    for label, f in labels():
        cur = _current_for(ctx, model, longest.layer, round(wn * f))
        entry = {
            "id": f"cw_{variant}",
            "from": pin_token(fa, src.pad),
            "to": pin_token(fb, dst.pad),
            "current_a": float(f"{cur:.6g}"),
        }
        intent = with_entries(ctx, "current_paths", [entry])
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "CURRENT-WIDTH", "SOFT", sorted({fa.ref, fb.ref}), (), wn,
                round(wn * f), "mm", routing=routing, intent=intent, reference_intent=intent, nets=(net,),
                note=f"{net}: neck of {nm_to_mm(wn):g} mm for {nm_to_mm(neck_len):g} mm under {cur:.3g} A",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- probes


def probe(
    ctx: D.BoardCtx, rule: str, overrides: Sequence[str], intent: Mapping[str, Any] | None = None
) -> list[Mapping[str, Any]]:
    """Violations of ``rule`` on the unmodified board with parameter overrides (limit 0 lists every measured
    value). Nothing is written; the run's ruleset is reused."""
    base = ctx.ruleset if ctx.ruleset is not None else D.default_run_ruleset(default_ruleset())
    rs = base.with_param_overrides(list(overrides))
    body = D.lint_state(ctx.static, ctx.placement, ctx.routing, intent or ctx.intent, ctx.facts, rs)
    return [v for v in body["violations"] if v["rule"] == rule]


# --------------------------------------------------------------------------- EDGE-COURTYARD


def _cy_out(fp: Footprint, pose: D.Pose, outline: Any) -> int:
    """How far the courtyard lies outside the outline (``defects._outside`` measures pad copper)."""
    return max((outside_distance(p, outline) for p in D._polys_at(fp, pose)), default=0)


def gen_courtyard_edge(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Push a small discrete part toward the nearest edge until its courtyard overhangs by 1.1x, 2x, 5x the
    reporting minimum while every pad stays inside the outline (control 0.9x)."""
    kind = "courtyard_edge"
    sweep = D._sweep_mm(ctx.limits, "EDGE-COURTYARD", ("min_overhang_mm",), (0.2, 0.4, 0.8), control=True)
    roles = {
        r.strip() for r in str(ctx.limits.get("EDGE-COURTYARD", "check_roles", "")).split(",") if r.strip()
    }
    outline = ctx.placement.outline
    base = ctx.base_refs("EDGE-COURTYARD") | ctx.base_refs("HARD-OUTLINE")
    cands: list[tuple[int, int, tuple[int, int], int, int]] = []
    for r in D._eligible_rows(ctx, None, smd_only=False):
        fp = ctx.static.footprints[r]
        if fp.ref in base or (ctx.role(r) and ctx.role(r) not in roles):
            continue
        pose = ctx.pose(r)
        b = D._bbox_of(D._polys_at(fp, pose))
        if b is None or _cy_out(fp, pose, outline) != 0:
            continue
        c = D._centre(b)
        q = D._nearest_boundary_point(outline, c)
        de = D._dist(c, q)
        if de == 0:
            continue
        u = (D.div_round((q[0] - c[0]) * D.Q30, de), D.div_round((q[1] - c[1]) * D.Q30, de))
        cy = max(
            D.div_round((x - c[0]) * u[0] + (y - c[1]) * u[1], D.Q30)
            for p in D._polys_at(fp, pose)
            for x, y in p.pts.tolist()
        )
        pad = max(
            D.div_round((x - c[0]) * u[0] + (y - c[1]) * u[1], D.Q30)
            for pd in fp.pads
            for x, y in pad_box_on_board_pts(pd, pose)
        )
        cands.append((cy - pad, r, u, de, max(b[2] - b[0], b[3] - b[1])))
    need = max(d for _, d, _ in sweep) + mm_to_nm(0.05)
    cands = sorted(cands, key=lambda t: (-t[0], t[1]))
    natural = [c for c in cands if c[0] >= need]
    cands = (natural or cands)[:12]
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return [
            Skip(kind, variant, m, "no small discrete part with a courtyard inside the outline")
            for m, _, _ in sweep
        ]
    margin, row, u, de, ext = cand
    fp = ctx.static.footprints[row]
    static = ctx.static
    grown = ""
    if margin < need:
        # the library courtyard hugs the pads: give this part a courtyard 0.2 mm wider than the deepest overhang
        m = need + mm_to_nm(0.2)
        xs = [x for pd in fp.pads for x in (pd.at[0] - pd.size[0] // 2 - 0, pd.at[0] + pd.size[0] // 2)]
        ys = [y for pd in fp.pads for y in (pd.at[1] - pd.size[1] // 2, pd.at[1] + pd.size[1] // 2)]
        reach = max(max(pd.size) for pd in fp.pads) // 2
        xs = [pd.at[0] + sg * reach for pd in fp.pads for sg in (-1, 1)]
        ys = [pd.at[1] + sg * reach for pd in fp.pads for sg in (-1, 1)]
        box = np.array(
            [
                [min(xs) - m, min(ys) - m],
                [max(xs) + m, min(ys) - m],
                [max(xs) + m, max(ys) + m],
                [min(xs) - m, max(ys) + m],
            ],
            dtype=np.int64,
        )
        fp = replace(fp, courtyard_mount=(Polygon(box),), courtyard_opposite=())
        static = replace(
            ctx.static, footprints=tuple(fp if i == row else f for i, f in enumerate(ctx.static.footprints))
        )
        grown = f"; courtyard widened to {nm_to_mm(m):g} mm beyond the pads"
    pose0 = ctx.pose(row)
    out: list[Result] = []
    for label, d, factor in sweep:

        def pose_at(sh: int) -> D.Pose:
            dx, dy = D._along((0, 0), u, sh)
            return (pose0[0] + dx, pose0[1] + dy, pose0[2], pose0[3])

        sh = D.solve_monotone(
            lambda t: _cy_out(fp, pose_at(t), outline), 0, de + ext + d + 1_000_000, d, D._tol(d)
        )
        if sh is None:
            out.append(Skip(kind, variant, label, "no shift reaches the overhang"))
            continue
        pose = pose_at(sh)
        if any(outside_distance(pad_box_on_board(pd, *pose), outline) > 0 for pd in fp.pads):
            out.append(
                Skip(
                    kind,
                    variant,
                    label,
                    "pads leave the outline before the courtyard overhangs this far (HARD-OUTLINE)",
                )
            )
            continue
        moves = {row: pose}
        names = [n for n in D._score(ctx, moves)[2] if n != "outline"]
        out.append(
            D._base_defect(
                ctx, kind, variant, label, factor, "EDGE-COURTYARD", "SOFT", (fp.ref,), (fp.ref,),
                _cy_out(fp, pose, outline), ctx.limits.mm("EDGE-COURTYARD", "min_overhang_mm"), "mm",
                placement=D._apply(ctx.placement, moves), static=static, side_effects=D._effects(names),
                note=f"{fp.ref} pushed to the edge, courtyard margin beyond pads {nm_to_mm(margin):.2f} mm{grown}",
            )
        )  # fmt: skip
    return out


def pad_box_on_board_pts(pad: Pad, pose: D.Pose) -> list[tuple[int, int]]:
    return [(int(a), int(b)) for a, b in pad_box_on_board(pad, *pose).pts.tolist()]


# --------------------------------------------------------------------------- ESD-FIRST


def gen_esd_behind(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Move a protection part so another part on the connector's net is reached before it, by 1.1x, 2x, 5x the
    order tolerance (control 0.9x). Judged in placement mode (copper does not move with a part)."""
    kind = "esd_behind"
    tol = ctx.limits.mm("ESD-FIRST", "order_tol_mm") or 0
    if not tol:
        return skips(kind, variant, "order tolerance is 0")
    base = ctx.base_refs("ESD-FIRST")
    cands: list[tuple[int, int, int, int, int, str]] = []
    for kr, kfp in enumerate(ctx.static.footprints):
        if ctx.role(kr) != "connector" or kfp.ref in base or not ref_unique(ctx, kfp.ref):
            continue
        for kp, kpad in enumerate(kfp.pads):
            net = kpad.net
            if net is None or net_kind(ctx, net) not in ("signal", "power"):
                continue
            if sum(1 for q in kfp.pads if q.net == net) != 1:
                continue  # the rule judges every connector pad of the net on its own
            kpt = point_to_board(kpad.at, *ctx.pose(kr))
            tvs: list[int] = []
            oth: list[tuple[int, int]] = []
            for r, fp in enumerate(ctx.static.footprints):
                if r == kr or not any(p.net == net for p in fp.pads):
                    continue
                role = ctx.role(r)
                val = fp.field("Value") or ""
                if esd_parts.is_protection(fp.ref, fp.lib_id, val, role):
                    tvs.append(r)
                elif role not in ("connector", "test_point", "mechanical") and not esd_parts.series_kind(
                    fp.ref, fp.lib_id, val, role
                ):
                    d = min(D._dist(kpt, point_to_board(p.at, *ctx.pose(r))) for p in fp.pads if p.net == net)
                    oth.append((d, r))
            if len(tvs) != 1 or not oth:
                continue
            t = tvs[0]
            dt = min(
                D._dist(kpt, point_to_board(p.at, *ctx.pose(t)))
                for p in ctx.static.footprints[t].pads
                if p.net == net
            )
            dx, x = min(oth)
            if (
                dt + tol >= dx
                or ctx.placement.locked[t]
                or not ref_unique(ctx, ctx.static.footprints[t].ref)
                or not ref_unique(ctx, ctx.static.footprints[x].ref)
            ):
                continue
            cands.append((kr, kp, t, x, dx, net))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(
            kind, variant, "no connector net with one protection part placed first and another part behind it"
        )
    kr, kp, t, x, dx, net = cand
    kfp, tfp, xfp = ctx.static.footprints[kr], ctx.static.footprints[t], ctx.static.footprints[x]
    kpt = point_to_board(kfp.pads[kp].at, *ctx.pose(kr))
    tpads = [i for i, p in enumerate(tfp.pads) if p.net == net]
    rng = ctx.rng(kind, variant)
    out: list[Result] = []
    for label, f in labels():
        m = round(tol * f)
        got = D._place_at_distance(ctx, [t], t, [{i: [kpt] for i in tpads}], dx + m, rng)
        if got is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, dm, names = got
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "ESD-FIRST", "SOFT", (kfp.ref, tfp.ref, xfp.ref), (tfp.ref,),
                dm - dx, tol, "mm", placement=D._apply(ctx.placement, moves), side_effects=D._effects(names),
                note=f"{tfp.ref} moved behind {xfp.ref} on {net} (connector {kfp.ref})", hint_has="",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- LOOP-AREA


def _shoelace(pts: Sequence[tuple[int, int]]) -> int:
    n = len(pts)
    return abs(sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))) // 2


def gen_loop_far(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Name a decoupling loop (IC supply pin, cap supply pad, cap ground pad, IC ground pin) as a hot loop and
    move the cap so the placement-estimate area is 1.1x, 2x, 5x the starting area; control 0.9x (smaller)."""
    kind = "loop_far"
    names = [n for n, _ in labels()]
    cands: list[tuple[int, int, int, int, int, int, int]] = []
    for row, supply, pads, pins in D._decap_candidates(ctx):
        cfp = ctx.static.footprints[row]
        if not ref_unique(ctx, cfp.ref):
            continue
        gpads = [
            i
            for i, p in enumerate(cfp.pads)
            if p.net and p.net != supply and net_kind(ctx, p.net) == "ground"
        ]
        if not gpads:
            continue
        ic, ip = pins[0]
        ifp = ctx.static.footprints[ic]
        gnet = cfp.pads[gpads[0]].net
        ig = [i for i, p in enumerate(ifp.pads) if p.net == gnet]
        if not ig or not ref_unique(ctx, ifp.ref):
            continue
        ips = point_to_board(ifp.pads[ip].at, *ctx.pose(ic))
        ig0 = min(ig, key=lambda i: D._dist2(point_to_board(ifp.pads[i].at, *ctx.pose(ic)), ips))
        toks = [pin_token(ifp, ip), pin_token(cfp, pads[0]), pin_token(cfp, gpads[0]), pin_token(ifp, ig0)]
        if None in toks:
            continue
        cands.append((row, pads[0], gpads[0], ic, ip, ig0, 0))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no decoupling capacitor with a unique supply pin and ground pin", names)
    row, cs, cg, ic, ip, ig, _ = cand
    cfp, ifp = ctx.static.footprints[row], ctx.static.footprints[ic]
    pose = ctx.pose(row)
    fixed = [
        point_to_board(ifp.pads[ip].at, *ctx.pose(ic)),
        None,
        None,
        point_to_board(ifp.pads[ig].at, *ctx.pose(ic)),
    ]
    off_s = (
        point_to_board(cfp.pads[cs].at, *pose)[0] - pose[0],
        point_to_board(cfp.pads[cs].at, *pose)[1] - pose[1],
    )
    off_g = (
        point_to_board(cfp.pads[cg].at, *pose)[0] - pose[0],
        point_to_board(cfp.pads[cg].at, *pose)[1] - pose[1],
    )

    def area_at(dx: int, dy: int) -> int:
        pts = [
            fixed[0],
            (pose[0] + dx + off_s[0], pose[1] + dy + off_s[1]),
            (pose[0] + dx + off_g[0], pose[1] + dy + off_g[1]),
            fixed[3],
        ]
        return _shoelace([p for p in pts if p is not None])

    a0 = area_at(0, 0)
    if a0 < mm_to_nm(0.1) ** 2:
        return skips(kind, variant, "starting loop area is almost zero", names)
    toks = [pin_token(ifp, ip), pin_token(cfp, cs), pin_token(cfp, cg), pin_token(ifp, ig)]
    intent = with_entries(ctx, "hot_loops", [{"id": f"hl_{variant}", "pins": toks}])
    phase = ctx.rng(kind, variant).randrange(D.FULL_TURN_MDEG // D.DIRECTIONS)
    out: list[Result] = []
    for label, f in labels():
        target = round(a0 * f)
        options: list[tuple[int, Mapping[int, D.Pose], Any]] = []
        for k in range(D.DIRECTIONS):
            u = D._unit(k, D.DIRECTIONS, phase)
            best = None
            for step in range(0, 400):  # 0.1 mm steps up to 40 mm
                s = step * 100_000
                dx, dy = D._along((0, 0), u, s)
                a = area_at(dx, dy)
                if best is None or abs(a - target) < abs(best[1] - target):
                    best = (s, a)
                if a > target * 1.2 and f >= 1:
                    break
            if best and abs(best[1] - target) <= max(target // 50, 5_000_000):
                dx, dy = D._along((0, 0), u, best[0])
                options.append((k, {row: (pose[0] + dx, pose[1] + dy, pose[2], pose[3])}, best[1]))
        got = D._best(ctx, options)
        if got is None:
            out.append(Skip(kind, variant, label, "no direction reaches the area"))
            continue
        moves, a, nm_ = got
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "LOOP-AREA", "SOFT", (), (cfp.ref,), a, round(a0), "mm2",
                placement=D._apply(ctx.placement, moves), intent=intent, reference_intent=intent,
                side_effects=D._effects(nm_), note=f"{cfp.ref} loop to {ifp.ref}; start {a0 / 1e12:.3f} mm2",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- RET-PATH


def _keyhole(pts: Any, centre: tuple[int, int], u: tuple[int, int], length: int, width: int) -> Any:
    """Ring ``pts`` with a rectangular hole (``length`` along u, ``width`` across) joined by a zero-width bridge."""
    import numpy as np

    ux, uy = unit_nm((0, 0), u, 1_000_000)
    vx, vy = -uy, ux
    hl, hw = length / 2 / 1_000_000, width / 2 / 1_000_000
    corners = [
        (round(centre[0] + sa * hl * ux + sb * hw * vx), round(centre[1] + sa * hl * uy + sb * hw * vy))
        for sa, sb in ((-1, -1), (1, -1), (1, 1), (-1, 1))
    ]
    area = sum(
        int(pts[i][0]) * int(pts[(i + 1) % len(pts)][1]) - int(pts[(i + 1) % len(pts)][0]) * int(pts[i][1])
        for i in range(len(pts))
    )
    harea = sum(
        corners[i][0] * corners[(i + 1) % 4][1] - corners[(i + 1) % 4][0] * corners[i][1] for i in range(4)
    )
    if (area > 0) == (harea > 0):
        corners.reverse()
    j = min(
        range(len(pts)), key=lambda i: (int(pts[i][0]) - centre[0]) ** 2 + (int(pts[i][1]) - centre[1]) ** 2
    )
    ring = (
        [tuple(map(int, p)) for p in pts[: j + 1]]
        + corners
        + [corners[0]]
        + [tuple(map(int, p)) for p in pts[j:]]
    )
    return np.array(ring, dtype=np.int64)


def gen_plane_slot(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Cut a slot into the reference plane under a straight stretch of a high-speed track: the void run along the
    track is 1.1x, 2x, 5x the minimum void run (control 0.9x)."""
    kind = "plane_slot"
    limit = ctx.limits.mm("RET-PATH", "min_void_run_mm") or 0
    esc = ctx.limits.mm("RET-PATH", "escape_mm") or 0
    min_cov = Fraction(str(ctx.limits.get("RET-PATH", "min_ref_coverage", 0.5)))
    if not limit:
        return skips(kind, variant, "void run limit is 0")
    model = copper_of(ctx)
    base_nets = {n for v in ctx.baseline["violations"] if v["rule"] == "RET-PATH" for n in v.get("nets", ())}

    def pads_near(net: str, pt: tuple[int, int], r: int) -> bool:
        return any(D._dist(model.pad(p).center[:2], pt) < r for p in model.net_pads(net))

    cands: list[tuple[int, str, int, int]] = []
    last = len(model.layers) - 1
    for ti, t in enumerate(ctx.routing.tracks):
        net = t.net
        if net is None or net in base_nets or net_kind(ctx, net) != "signal":
            continue
        layer = model.layer_of(t.layer)
        if layer not in (0, last):
            continue
        ln = seg_len(t.start, t.end)
        if ln < mm_to_nm(3.0):
            continue
        prof = model.reference_profile(t.start, t.end, layer, min_coverage=min_cov)
        if len(prof.qualifying) != 1 or prof.uncovered or not prof.covers:
            continue
        isl = {c.island for c in prof.covers}
        if len(isl) != 1:
            continue
        cands.append((ti, net, ln, prof.qualifying[0]))
    cands.sort(key=lambda c: (-c[2], c[0]))
    cand = pick(ctx, kind, cands[:30], variant)
    if cand is None:
        return skips(kind, variant, "no straight stretch of a signal track over one reference plane")
    ti, net, ln, ref_layer = cand
    t = ctx.routing.tracks[ti]
    mid = lerp(t.start, t.end, 0.5)
    prof = model.reference_profile(t.start, t.end, model.layer_of(t.layer) or 0, min_coverage=min_cov)
    iid = prof.covers[0].island
    isl = next(i for i in model.islands_on(ref_layer) if i.id == iid)
    intent = with_entries(
        ctx, "net_classes", [{"id": f"rp_hs_{variant}", "nets": [net], "kind": "high_speed"}]
    )
    width = t.width + mm_to_nm(0.4)
    margin = esc + mm_to_nm(0.5)
    out: list[Result] = []
    for label, f in labels():
        length = round(limit * f)
        if length + 2 * margin > ln or pads_near(net, mid, length // 2 + margin + 1):
            out.append(Skip(kind, variant, label, "the straight stretch is too short for this void run"))
            continue
        zones = list(ctx.routing.zones)
        z = zones[isl.zone]
        filled = list(z.filled)
        fp = filled[isl.ring_index]
        ring = _keyhole(fp.polygon.pts, mid, (t.end[0] - t.start[0], t.end[1] - t.start[1]), length, width)
        filled[isl.ring_index] = replace(fp, polygon=type(fp.polygon)(ring))
        zones[isl.zone] = replace(z, filled=tuple(filled))
        routing = replace(ctx.routing, zones=tuple(zones))
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "RET-PATH", "SOFT", (), (), length, limit, "mm",
                routing=routing, intent=intent, reference_intent=intent, nets=(net,),
                note=f"slot of {nm_to_mm(length):g} mm in {model.layers[ref_layer]} under {net}",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- DIFF-COUPLE


def _pair_cands(ctx: D.BoardCtx, model: CopperModel) -> list[tuple[str, str, int, int, list[int], list[int]]]:
    """Facts pairs whose two nets run between the same two parts, fully routed: ``(p, n, len p, len n,
    longest-track path steps' track indices of p, of n)``."""
    ids = _ids(model)
    out = []
    for c in ctx.facts.get("diff_pair_candidates", ()):
        p, n = str(c.get("p", "")), str(c.get("n", ""))
        legs = []
        for net in (p, n):
            pads = model.net_pads(net)
            if len({r.fp for r in pads}) != 2 or len(pads) > 4 or model.net_islands(net):
                legs = []
                break
            g = model.net(net)
            if not g.is_fully_routed():
                legs = []
                break
            tr = pp.diameter(g, pads)
            if tr is None:
                legs = []
                break
            legs.append(
                (tr.length, [ids[st.item] for st in tr.steps if st.kind == "track" and st.item in ids], tr)
            )
        if len(legs) == 2 and {r.fp for r in model.net_pads(p)} == {r.fp for r in model.net_pads(n)}:
            out.append((p, n, legs[0][0], legs[1][0], legs[0][1], legs[1][1]))
    return out


def _detour(
    t: Track, a_frac: float, b_frac: float, off: int, sign: int, uuids: Sequence[str]
) -> tuple[Track, ...]:
    """Replace track ``t`` by a version whose middle stretch [a, b] is displaced by ``off`` sideways (adds
    2 * off of copper, and leaves ``|ab|`` of it displaced)."""
    p1, p2 = lerp(t.start, t.end, a_frac), lerp(t.start, t.end, b_frac)
    nx, ny = perp_nm(t.start, t.end, off)
    q1, q2 = (p1[0] + sign * nx, p1[1] + sign * ny), (p2[0] + sign * nx, p2[1] + sign * ny)
    return (
        replace(t, end=p1),
        replace(t, start=p1, end=q1, uuid=uuids[0]),
        replace(t, start=q1, end=q2, uuid=uuids[1]),
        replace(t, start=q2, end=p2, uuid=uuids[2]),
        replace(t, start=p2, uuid=uuids[3]),
    )


def _pick_sign(
    partner_pts: Sequence[tuple[int, int]], t: Track, a_frac: float, b_frac: float, off: int
) -> int:
    best, sg_best = -1, 1
    for sg in (1, -1):
        nx, ny = perp_nm(t.start, t.end, off)
        tip = lerp(t.start, t.end, (a_frac + b_frac) / 2)
        tip = (tip[0] + sg * nx, tip[1] + sg * ny)
        d = min((D._dist2(tip, o) for o in partner_pts), default=0)
        if d > best:
            best, sg_best = d, sg
    return sg_best


def gen_diff_skew(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Lengthen the longer leg of a differential pair by a detour so the skew is 1.1x, 2x, 5x the limit."""
    kind = "diff_skew"
    limit = ctx.limits.mm("DIFF-COUPLE", "max_skew_mm") or 0
    model = copper_of(ctx)
    base_nets = {
        n for v in ctx.baseline["violations"] if v["rule"] == "DIFF-COUPLE" for n in v.get("nets", ())
    }
    cands = [c for c in _pair_cands(ctx, model) if c[0] not in base_nets and c[5] and c[4]]
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no fully routed differential pair between two parts")
    p, n, lp, ln, tp, tn = cand
    longer, other, tracks = (p, n, tp) if lp >= ln else (n, p, tn)
    s0 = abs(lp - ln)
    ti = max(tracks, key=lambda i: seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end))
    t = ctx.routing.tracks[ti]
    partner = [pt for tr in ctx.routing.tracks if tr.net == other for pt in (tr.start, tr.end)]
    out: list[Result] = []
    for label, f in labels():
        extra = round(limit * f) - s0
        if extra <= 0:
            out.append(Skip(kind, variant, label, "the pair already is at or above this skew"))
            continue
        off = extra // 2
        sign = _pick_sign(partner, t, 0.35, 0.65, off)
        pieces = _detour(t, 0.35, 0.65, off, sign, [stable_uuid(kind, variant, k) for k in range(4)])
        routing = with_tracks(ctx.routing, replace_index={ti: pieces})
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "DIFF-COUPLE", "SOFT", (), (), s0 + 2 * off, limit, "mm",
                routing=routing, nets=(p, n), hint_has="skew is",
                note=f"{longer} lengthened by {nm_to_mm(2 * off):g} mm (start skew {nm_to_mm(s0):g} mm)",
            )
        )  # fmt: skip
    return out


def gen_sym_skew(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Declare a routed differential pair as symmetric analog legs and lengthen the longer leg by a detour so
    the length difference is 1.1x, 2x, 5x the SYM-DIFF limit (control 0.9x)."""
    kind = "sym_skew"
    limit = ctx.limits.mm("SYM-DIFF", "max_length_diff_mm") or 0
    model = copper_of(ctx)
    cands = [c for c in _pair_cands(ctx, model) if c[5] and c[4]]
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no fully routed differential pair between two parts")
    p, n, lp, ln, tp, tn = cand
    longer, other, tracks = (p, n, tp) if lp >= ln else (n, p, tn)
    s0 = abs(lp - ln)
    ti = max(tracks, key=lambda i: seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end))
    t = ctx.routing.tracks[ti]
    partner = [pt for tr in ctx.routing.tracks if tr.net == other for pt in (tr.start, tr.end)]
    intent = with_entries(ctx, "symmetric_pairs", [{"id": f"sym_{variant}", "nets": [p, n]}])
    out: list[Result] = []
    for label, f in labels():
        extra = round(limit * f) - s0
        if extra <= 0:
            out.append(Skip(kind, variant, label, "the pair already is at or above this length difference"))
            continue
        off = extra // 2
        sign = _pick_sign(partner, t, 0.35, 0.65, off)
        pieces = _detour(t, 0.35, 0.65, off, sign, [stable_uuid(kind, variant, k) for k in range(4)])
        routing = with_tracks(ctx.routing, replace_index={ti: pieces})
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "SYM-DIFF", "SOFT", (), (), s0 + 2 * off, limit, "mm",
                routing=routing, intent=intent, reference_intent=intent, nets=(p, n), hint_has="legs differ",
                note=f"{longer} lengthened by {nm_to_mm(2 * off):g} mm (start difference {nm_to_mm(s0):g} mm)",
            )
        )  # fmt: skip
    return out


def gen_diff_uncoupled(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Pull a stretch of one leg of a differential pair 0.8 mm away from its partner so the uncoupled length is
    1.1x, 2x, 5x the limit (control 0.9x)."""
    kind = "diff_uncoupled"
    limit = ctx.limits.mm("DIFF-COUPLE", "max_uncoupled_mm") or 0
    esc = ctx.limits.mm("DIFF-COUPLE", "escape_mm") or 0
    model = copper_of(ctx)
    base_nets = {
        n for v in ctx.baseline["violations"] if v["rule"] == "DIFF-COUPLE" for n in v.get("nets", ())
    }
    cands = [c for c in _pair_cands(ctx, model) if c[0] not in base_nets and c[4]]
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no fully routed differential pair between two parts")
    p, n, lp, ln, tp, tn = cand
    u0 = max(
        (
            float(v["measured"])
            for v in probe(ctx, "DIFF-COUPLE", ["DIFF-COUPLE.max_uncoupled_mm=0"])
            if set(v.get("nets", ())) >= {p, n} and "uncoupled" in str(v.get("hint", ""))
        ),
        default=0.0,
    )
    u0 = mm_to_nm(u0)
    ti = max(tp, key=lambda i: seg_len(ctx.routing.tracks[i].start, ctx.routing.tracks[i].end))
    t = ctx.routing.tracks[ti]
    tl = seg_len(t.start, t.end)
    partner = [pt for tr in ctx.routing.tracks if tr.net == n for pt in (tr.start, tr.end)]
    off = mm_to_nm(0.8)
    out: list[Result] = []
    for label, f in labels():
        target = round(limit * f)
        run = target - u0 - 2 * off
        if run < mm_to_nm(0.3):
            out.append(Skip(kind, variant, label, "the pair is already close to this uncoupled length"))
            continue
        if run + 2 * esc + mm_to_nm(0.5) > tl:
            out.append(Skip(kind, variant, label, "the longest track of the leg is too short for this run"))
            continue
        a, b = 0.5 - run / (2 * tl), 0.5 + run / (2 * tl)
        sign = _pick_sign(partner, t, a, b, off)
        pieces = _detour(t, a, b, off, sign, [stable_uuid(kind, variant, k) for k in range(4)])
        routing = with_tracks(ctx.routing, replace_index={ti: pieces})
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "DIFF-COUPLE", "SOFT", (), (), u0 + run + 2 * off, limit, "mm",
                routing=routing, nets=(p, n), hint_has="uncoupled",
                note=f"{p} pulled {nm_to_mm(off):g} mm away over {nm_to_mm(run):g} mm (start uncoupled {nm_to_mm(u0):g} mm)",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- TOMBSTONE


def gen_tombstone_asym(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Add same-net copper around one pad of an 0402 part until the contact ratio of its two pads is 1.1x, 2x, 5x
    the limit (control 0.9x). Ratios beyond what the pad ring can hold are skipped."""
    kind = "tombstone_asym"
    limit = float(ctx.limits.get("TOMBSTONE", "max_ratio", 6.0))
    delta = mm_to_nm(float(ctx.limits.get("TOMBSTONE", "delta_um", 50.0)) / 1000)
    floor = mm_to_nm(float(ctx.limits.get("TOMBSTONE", "c_floor_mm", 0.1)))
    classes = {c.strip() for c in str(ctx.limits.get("TOMBSTONE", "tombstone_classes", "")).split(",")}
    model = copper_of(ctx)
    comps = ctx.components()
    base = ctx.base_refs("TOMBSTONE")
    cands: list[tuple[int, int, int]] = []
    for row, fp in enumerate(ctx.static.footprints):
        pads = [i for i, pd in enumerate(fp.pads) if pd.kind is not PadKind.NPTH]
        if len(pads) != 2 or fp.ref in base or not ref_unique(ctx, fp.ref):
            continue
        if any(fp.pads[i].kind not in (PadKind.SMD, PadKind.CONNECT) or fp.pads[i].net is None for i in pads):
            continue
        if str(comps.get(fp.key, {}).get("package_class", "")) not in classes:
            continue
        pose = ctx.pose(row)
        if any(pad_abs_angle(fp.pads[i].angle, pose[2], pose[3]) % 90_000 for i in pads):
            continue
        cands.append((row, pads[0], pads[1]))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(kind, variant, "no two-pad part of a small package class with both pads netted")
    row, pa, pb = cand
    fp = ctx.static.footprints[row]
    refs = [PadRef(row, pa), PadRef(row, pb)]
    cw = [model.contact_width(r, delta) for r in refs]
    big_i = 0 if cw[0] >= cw[1] else 1
    small = cw[1 - big_i]
    den = max(small, floor)
    a_ref = refs[big_i]
    pc = model.pad(a_ref)
    layer = pc.layers[0]
    ring_pts = model.contact_ring(a_ref, delta)
    xs, ys = [q[0] for q in ring_pts], [q[1] for q in ring_pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    perim = 2 * ((x1 - x0) + (y1 - y0))
    shapes0 = model.copper_shapes(pc.net or "", layer, (x0 - 1, y0 - 1, x1 + 1, y1 + 1))
    pad_net = pc.net or ""
    big = mm_to_nm(3.0)

    def island(xr: int) -> Polygon:
        pts = np.array(
            [[x0 - big, y0 - big], [xr, y0 - big], [xr, y1 + big], [x0 - big, y1 + big]], dtype=np.int64
        )
        return Polygon(pts)

    def covered(xr: int) -> int:
        from copperlint.copper import Ring
        from copperlint.copper.kernels import polyline_covered_length

        return polyline_covered_length(ring_pts, [*shapes0, Ring(island(xr))], closed=True)

    out: list[Result] = []
    for label, f in labels():
        want = limit * f * den
        have = cw[big_i]
        if want <= have:
            out.append(Skip(kind, variant, label, "the pad is already at or above this contact"))
            continue
        if want > 0.97 * perim:
            out.append(Skip(kind, variant, label, "the pad ring is too short to hold this ratio"))
            continue
        lo, hi = x0, x1 + mm_to_nm(0.01)
        for _ in range(24):
            mid = (lo + hi) // 2
            if covered(mid) < want:
                lo = mid
            else:
                hi = mid
        got = covered(hi)
        if got > want * 1.05 + mm_to_nm(0.02):
            out.append(
                Skip(
                    kind, variant, label, "the pad geometry steps over this contact (no island edge gives it)"
                )
            )
            continue
        poly = island(hi)
        zone = Zone(
            (model.layers[layer],),
            poly,
            (FilledPolygon(model.layers[layer], poly),),
            pad_net,
            f"recall_island_{variant}",
            0,
            stable_uuid(kind, variant, 1),
            True,
            False,
            "solid",
        )
        routing = replace(ctx.routing, zones=(*ctx.routing.zones, zone))
        got = covered(hi)
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "TOMBSTONE", "SOFT", (fp.ref,), (fp.ref,), None, None, "ratio",
                routing=routing,
                note=f"{fp.ref} pad {fp.pads[pa if big_i == 0 else pb].number}: contact {nm_to_mm(have):.2f} -> {nm_to_mm(got):.2f} mm, other pad {nm_to_mm(small):.2f} mm; ratio {got / den:.1f} (limit {limit:g})",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- KELVIN


def gen_kelvin_merge(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Make a 2-pad resistor a 10 mohm shunt, rebuild its net as current track plus sense track, and join the
    sense track to the current path 1.1x, 2x, 5x the shared-length limit from the pad edge (control 0.9x)."""
    kind = "kelvin_merge"
    limit = ctx.limits.mm("KELVIN", "max_shared_mm") or 0
    model = copper_of(ctx)
    base = ctx.base_refs("KELVIN")
    cands: list[tuple[int, int, PadRef, PadRef]] = []
    power_types = ("power_in", "power_out", "no_connect")
    for row, fp in enumerate(ctx.static.footprints):
        if not re.match(r"^R\d", fp.ref) or fp.ref in base or not ref_unique(ctx, fp.ref):
            continue
        netted = [i for i, pd in enumerate(fp.pads) if pd.net is not None]
        if len(netted) != 2 or any(fp.pads[i].kind is not PadKind.SMD for i in netted):
            continue
        for i in netted:
            net = fp.pads[i].net or ""
            if model.net_islands(net) or net_kind(ctx, net) in ("ground", "power"):
                continue
            pads = model.net_pads(net)
            if len(pads) > 6:
                continue
            sense = [
                r
                for r in pads
                if r.fp != row
                and ctx.role(r.fp) == "ic"
                and ctx.static.footprints[r.fp].pads[r.pad].pintype not in power_types
            ]
            other = [r for r in pads if r.fp != row and r not in sense]
            if not sense or not other:
                continue
            s, q = sense[0], other[0]
            pr = PadRef(row, i)
            layers = {model.pad(x).layers for x in (pr, s, q)}
            if len(layers) != 1 or len(next(iter(layers))) != 1:
                continue
            if (
                not ref_unique(ctx, ctx.static.footprints[s.fp].ref)
                or pin_token(ctx.static.footprints[s.fp], s.pad) is None
            ):
                continue
            cands.append((row, i, s, q))
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(
            kind, variant, "no 2-pad resistor whose net has a sense pin and one other pin on one layer"
        )
    row, pi, s, q = cand
    fp = ctx.static.footprints[row]
    net = fp.pads[pi].net or ""
    pr = PadRef(row, pi)
    pcop = model.pad(pr)
    layer_name = model.layers[pcop.layers[0]]
    pc, qc, sc = pcop.center, model.pad(q).center, model.pad(s).center
    dpq = seg_len(pc, qc)
    if dpq < mm_to_nm(1.0):
        return skips(kind, variant, "the current pad and the other pin are too close")
    ring = pcop.ring
    inside = 0
    for k in range(0, dpq, 10_000):
        pt = lerp(pc, qc, k / dpq)
        if ring.contains(pt) < 0:
            break
        inside = k
    inside += 10_000
    fields = tuple(sorted({**dict(fp.fields), "Value": "0R01"}.items()))
    new_fp = replace(fp, fields=fields)
    static = replace(
        ctx.static, footprints=tuple(new_fp if i == row else f for i, f in enumerate(ctx.static.footprints))
    )
    keep = replace(
        ctx.routing,
        tracks=tuple(t for t in ctx.routing.tracks if t.net != net),
        arcs=tuple(a for a in ctx.routing.arcs if a.net != net),
        vias=tuple(v for v in ctx.routing.vias if v.net != net),
    )
    cur = Track(pc, qc, mm_to_nm(0.3), layer_name, net, stable_uuid(kind, variant, 1))
    ifp = ctx.static.footprints[s.fp]
    out: list[Result] = []
    for label, f in labels():
        d = round(limit * f)
        if inside + d + mm_to_nm(0.2) > dpq:
            out.append(Skip(kind, variant, label, "the current track is too short for this shared length"))
            continue
        tap = lerp(pc, qc, (inside + d) / dpq)
        nx, ny = perp_nm(pc, qc, mm_to_nm(1.5))
        sg = 1 if (sc[0] - tap[0]) * nx + (sc[1] - tap[1]) * ny >= 0 else -1
        way = (tap[0] + sg * nx, tap[1] + sg * ny)
        lo = (
            int(pcop.polygon.pts[:, 0].min()) - mm_to_nm(0.15),
            int(pcop.polygon.pts[:, 1].min()) - mm_to_nm(0.15),
        )
        hi = (
            int(pcop.polygon.pts[:, 0].max()) + mm_to_nm(0.15),
            int(pcop.polygon.pts[:, 1].max()) + mm_to_nm(0.15),
        )
        crosses = any(
            lo[0] <= pt[0] <= hi[0] and lo[1] <= pt[1] <= hi[1]
            for a_, b_ in ((sc, way), (way, tap))
            for pt in (lerp(a_, b_, k / 60) for k in range(61))
        )
        if crosses:
            out.append(
                Skip(
                    kind,
                    variant,
                    label,
                    "the sense line would run over the shunt pad (that is a Kelvin tap at the pad)",
                )
            )
            continue
        sense = (
            Track(sc, way, mm_to_nm(0.2), layer_name, net, stable_uuid(kind, variant, 2)),
            Track(way, tap, mm_to_nm(0.2), layer_name, net, stable_uuid(kind, variant, 3)),
        )
        routing = replace(keep, tracks=(*keep.tracks, cur, *sense))
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "KELVIN", "SOFT", (fp.ref, ifp.ref), (fp.ref,), d, limit, "mm",
                static=static, routing=routing, nets=(net,),
                note=f"{fp.ref} set to 0R01; net {net} rebuilt, sense from {ifp.ref} joins {nm_to_mm(d):g} mm from the pad edge",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- PROX-DECAP-TOPO


def gen_decap_loop(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Lengthen the supply copper between a decoupling capacitor and its pin with a detour so the loop is 1.1x, 2x,
    5x the loop limit (control 0.9x). The part stays where it is; the copper takes the longer way."""
    kind = "decap_loop"
    limit = ctx.limits.mm("PROX-DECAP-TOPO", "max_loop_mm") or 0
    model = copper_of(ctx)
    ids = _ids(model)
    probe_v = probe(ctx, "PROX-DECAP-TOPO", ["PROX-DECAP-TOPO.max_loop_mm=0.001"])
    loops = {
        tuple(v["refs"][:2]): float(v["measured"]) for v in probe_v if "Decap loop" in str(v.get("hint", ""))
    }
    base_order = {tuple(v["refs"][:2]) for v in ctx.baseline["violations"] if v["rule"] == "PROX-DECAP-TOPO"}
    cands: list[tuple[str, str, int, int, int, PadRef, PadRef]] = []
    for row, supply, pads, pins in D._decap_candidates(ctx):
        cfp = ctx.static.footprints[row]
        cc = point_to_board(cfp.pads[pads[0]].at, *ctx.pose(row))
        ic, ip = min(  # the pin the rule serves: the nearest one
            pins,
            key=lambda rp: (
                D._dist(cc, point_to_board(ctx.static.footprints[rp[0]].pads[rp[1]].at, *ctx.pose(rp[0]))),
                rp,
            ),
        )
        key = (cfp.ref, ctx.static.footprints[ic].ref)
        if key not in loops or key in base_order or not ref_unique(ctx, cfp.ref):
            continue
        g = model.net(supply)
        path = g.shortest_path(PadRef(row, pads[0]), PadRef(ic, ip))
        if path is None:
            continue
        tr = [st for st in path.steps if st.kind == "track" and st.item in ids]
        if not tr:
            continue
        best = max(tr, key=lambda st: (st.length, st.item))
        cands.append(
            (
                cfp.ref,
                supply,
                ids[best.item],
                mm_to_nm(loops[key]),
                best.length,
                PadRef(row, pads[0]),
                PadRef(ic, ip),
            )
        )
    cand = pick(ctx, kind, cands, variant)
    if cand is None:
        return skips(
            kind, variant, "no routed decoupling pair with a measurable loop and a track on its supply path"
        )
    cap, supply, ti, l0, tl, ca, ia = cand
    t = ctx.routing.tracks[ti]
    d0 = model.net(supply).pad_distance(ca, ia) or 0
    ic_ref = ctx.static.footprints[ia.fp].ref
    out: list[Result] = []
    for label, f in labels():
        extra = round(limit * f) - l0
        if extra <= 0:
            out.append(Skip(kind, variant, label, "the loop already is at or above this length"))
            continue
        off = extra // 2
        if off > mm_to_nm(30):
            out.append(Skip(kind, variant, label, "the detour would be longer than 30 mm"))
            continue
        pieces = _detour(t, 0.35, 0.65, off, 1, [stable_uuid(kind, variant, k) for k in range(4)])
        routing = with_tracks(ctx.routing, replace_index={ti: pieces})
        after = CopperModel(ctx.static, ctx.placement, routing, plane_nets=plane_nets(ctx)).net(supply)
        d1 = after.pad_distance(ca, ia)
        if d1 is None or d1 < d0 + round(1.8 * off):
            out.append(
                Skip(
                    kind,
                    variant,
                    label,
                    "a shorter supply path exists (a pour or parallel copper bypasses the detour)",
                )
            )
            continue
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "PROX-DECAP-TOPO", "SOFT", (cap, ic_ref), (), l0 + 2 * off, limit, "mm",
                routing=routing, hint_has="Decap loop",
                note=f"{cap} supply track detoured by {nm_to_mm(2 * off):g} mm (start loop {nm_to_mm(l0):g} mm)",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- PART-AD


def gen_part_cross(ctx: D.BoardCtx, variant: int) -> list[Result]:
    """Declare an analog and a digital partition around two ICs and their neighbours, then move a digital
    passive into the analog region by 0.1, 0.5, 2 mm (control: 0.1 mm clear of it)."""
    from copperlint.rules.builtin import part_ad as pa

    kind = "part_cross"
    names = [CONTROL, "0.1mm", "0.5mm", "2mm"]
    ics = [
        r
        for r in range(ctx.placement.n)
        if ctx.role(r) == "ic"
        and ctx.static.footprints[r].courtyard_mount
        and ref_unique(ctx, ctx.static.footprints[r].ref)
    ]
    if len(ics) < 2:
        return skips(kind, variant, "fewer than two ICs", names)

    def cluster(ic: int) -> list[int]:
        nets = {p.net for p in ctx.static.footprints[ic].pads if p.net and net_kind(ctx, p.net) == "signal"}
        rows = [
            r
            for r, f in enumerate(ctx.static.footprints)
            if r != ic
            and ctx.role(r) == "passive"
            and f.courtyard_mount
            and ref_unique(ctx, f.ref)
            and any(p.net in nets for p in f.pads)
            and D._dist(ctx.pose(r)[:2], ctx.pose(ic)[:2]) < mm_to_nm(10)  # type: ignore[arg-type]
        ]
        return [ic, *sorted(rows)]

    pairs = []
    for i, a in enumerate(ics):
        for b in ics[i + 1 :]:
            if D._dist(ctx.pose(a)[:2], ctx.pose(b)[:2]) < mm_to_nm(20):  # type: ignore[arg-type]
                continue
            ca, cb = cluster(a), cluster(b)
            if len(ca) >= 3 and len(cb) >= 3 and set(ca).isdisjoint(cb):
                pairs.append((a, b, ca, cb))
    pair = pick(ctx, kind, sorted(pairs, key=lambda t: (t[0], t[1])), variant)
    if pair is None:
        return skips(kind, variant, "no two ICs 20 mm apart with two or more neighbours each", names)
    a, b, ca, cb = pair
    polys = {r: pa.cy_polys(ctx.static.footprints[r], ctx.pose(r)) for r in ca + cb}
    allp = [[] for _ in range(ctx.placement.n)]
    for r, v in polys.items():
        allp[r] = list(v)
    # both partitions split their ground and have no region_mm: PART-AD measures the analog one by the one
    # hull around its components
    region = pa.outline_region([allp[r] for r in ca])
    if region is None:
        return skips(kind, variant, "no analog region", names)
    mover = cb[-1]
    mfp = ctx.static.footprints[mover]
    pose0 = ctx.pose(mover)
    rc = (
        sum(int(x) for h in region.hulls for x in h.pts[:, 0]) // sum(len(h) for h in region.hulls),
        sum(int(y) for h in region.hulls for y in h.pts[:, 1]) // sum(len(h) for h in region.hulls),
    )
    de = D._dist(pose0[:2], rc)  # type: ignore[arg-type]
    if de == 0:
        return skips(kind, variant, "part at the region centre", names)
    u = (D.div_round((rc[0] - pose0[0]) * D.Q30, de), D.div_round((rc[1] - pose0[1]) * D.Q30, de))

    def depth(sh: int) -> int:
        dx, dy = D._along((0, 0), u, sh)
        pose = (pose0[0] + dx, pose0[1] + dy, pose0[2], pose0[3])
        return pa.depth_in(pa.cy_polys(mfp, pose), region)

    first = next((sh for sh in range(0, de + 1, 50_000) if depth(sh) > 0), None)
    if first is None:
        return skips(kind, variant, "the part never reaches the region", names)
    toks = {
        "analog": [ctx.static.footprints[r].ref for r in ca],
        "digital": [ctx.static.footprints[r].ref for r in cb],
    }
    intent = with_entries(
        ctx,
        "partitions",
        [
            {
                "id": f"ana_{variant}",
                "kind": "analog",
                "components": toks["analog"],
                "ground_policy": "split_at_boundary",
            },
            {
                "id": f"dig_{variant}",
                "kind": "digital",
                "components": toks["digital"],
                "ground_policy": "split_at_boundary",
            },
        ],
    )
    out: list[Result] = []
    for label in names:
        if label == CONTROL:
            sh, want = max(0, first - 100_000), None
        else:
            want = mm_to_nm(float(label[:-2]))
            sh = D.solve_monotone(depth, first, de + 5_000_000, want, D._tol(want))
        if sh is None:
            out.append(Skip(kind, variant, label, "no shift reaches the depth"))
            continue
        dx, dy = D._along((0, 0), u, sh)
        moves = {mover: (pose0[0] + dx, pose0[1] + dy, pose0[2], pose0[3])}
        d = depth(sh)
        out.append(
            D._base_defect(
                ctx, kind, variant, label, None, "PART-AD", "SOFT", (mfp.ref,), (mfp.ref,), d if want else None, 0, "mm",
                placement=D._apply(ctx.placement, moves), intent=intent, reference_intent=intent, hint_has="sits",
                side_effects=D._effects(D._score(ctx, moves)[2]),
                note=f"{mfp.ref} (digital, next to {ctx.static.footprints[b].ref}) moved into the analog region of {ctx.static.footprints[a].ref}",
            )
        )  # fmt: skip
    return out


# --------------------------------------------------------------------------- registry

GENERATORS_M2: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "via_in_pad": gen_via_in_pad,
    "stub_branch": gen_stub_branch,
    "neck_width": gen_neck_width,
    "courtyard_edge": gen_courtyard_edge,
    "esd_behind": gen_esd_behind,
    "loop_far": gen_loop_far,
    "plane_slot": gen_plane_slot,
    "diff_skew": gen_diff_skew,
    "diff_uncoupled": gen_diff_uncoupled,
    "sym_skew": gen_sym_skew,
    "tombstone_asym": gen_tombstone_asym,
    "kelvin_merge": gen_kelvin_merge,
    "decap_loop": gen_decap_loop,
    "part_cross": gen_part_cross,
}

RULE_OF_KIND_M2: Final[Mapping[str, str]] = {
    "via_in_pad": "VIA-IN-PAD",
    "stub_branch": "STUB",
    "neck_width": "CURRENT-WIDTH",
    "courtyard_edge": "EDGE-COURTYARD",
    "esd_behind": "ESD-FIRST",
    "loop_far": "LOOP-AREA",
    "plane_slot": "RET-PATH",
    "diff_skew": "DIFF-COUPLE",
    "diff_uncoupled": "DIFF-COUPLE",
    "sym_skew": "SYM-DIFF",
    "tombstone_asym": "TOMBSTONE",
    "kelvin_merge": "KELVIN",
    "decap_loop": "PROX-DECAP-TOPO",
    "part_cross": "PART-AD",
}
