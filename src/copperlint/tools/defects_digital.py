# ruff: noqa: E501
"""Known-defect generators for the digital side of a converter board (TIMING-DELAY, DIFF-POLARITY, STACK-REF).

Same contract as ``defects``: a generator edits a copy of the in-memory model (never a file) and names the
rule that must fire.

* ``delay_skew``: a pair of nets (a differential pair candidate, both routed and measurable) becomes a scratch
  matched group whose delay-skew limit is twice the baseline skew (at least 20 ps); a bump (a U-shaped detour)
  is added to the slower net until the skew is 0.9x, 1.1x, 2x, 5x that limit (TIMING-DELAY).
* ``polarity_cross``: two differential pairs joined by series parts in the straight sense get the far nets of
  the two parts swapped, so that positive leads to negative (DIFF-POLARITY). Binary, one defect.
* ``stack_ref_plane``: the plane zones next to a layer that carries a judged net are removed (and the net is
  marked as a high-speed class in a scratch intent entry), so the layer loses its reference (STACK-REF).
  Binary, one defect; hosts are boards with a stack-up and a plane beside a routed pair.

Registered into ``defects.GENERATORS`` by ``defects`` itself; import ``copperlint.tools.defects``, not this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from fractions import Fraction
from typing import Any, Final

from copperlint.copper.values import CopperPath
from copperlint.core.model import Footprint, Track
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _delay as dly
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin import diff_polarity as dp
from copperlint.rules.builtin import timing_delay as td
from copperlint.tools import defects as D
from copperlint.tools.defects_m2 import (
    copper_of,
    labels,
    perp_nm,
    pick,
    plane_nets,
    seg_len,
    skips,
    stable_uuid,
    with_entries,
    with_tracks,
)

Result = D.Result
FS: Final = td.FS_PER_PS
MIN_LIMIT_PS: Final = 20.0
MIN_BUMP_BASE: Final = 4_000_000
"""A track shorter than this (nm) does not host a bump."""


def _model(ctx: D.BoardCtx) -> tuple[Any, Any, Any] | None:
    rctx = RuleContext(td.RULE_ID, 1.0, {}, facts=ctx.facts, params={})
    cm = copper_of(ctx)
    dm = dly.DelayModel.build(rctx, cm, plane_nets(ctx), ctx.static.stackup)
    return None if dm is None else (rctx, cm, dm)


def _nets_of_pairs(ctx: D.BoardCtx) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for c in ctx.facts.get("diff_pair_candidates", ()):
        out.append((str(c["p"]), str(c["n"])))
    return sorted(out)


def _path(cm: Any, net: str) -> CopperPath | None:
    got = td._single_path(cm, net)  # pyright: ignore[reportPrivateUsage]
    return None if isinstance(got, str) else got[0]


def gen_delay_skew(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "delay_skew"
    if ctx.ruleset is None or not ctx.static.stackup.from_file:
        return skips(kind, variant, "the board has no stack-up section")
    built = _model(ctx)
    assert built is not None
    rctx, cm, dm = built
    cands: list[tuple[str, str, int, str, CopperPath, int]] = []
    for p, n in _nets_of_pairs(ctx):
        paths = {x: _path(cm, x) for x in (p, n)}
        if any(v is None for v in paths.values()):
            continue
        delays = {x: dm.path(v) for x, v in paths.items() if v is not None}
        if any(d is None for d in delays.values()):
            continue
        tot = {x: d.total_fs for x, d in delays.items() if d is not None}
        hi, lo = (p, n) if tot[p] >= tot[n] else (n, p)
        hp = paths[hi]
        assert hp is not None
        ids = {cm.track_id(i): i for i in cm.net_tracks(hi)}
        steps = [s for s in hp.steps if s.kind == "track" and s.item in ids and s.length >= MIN_BUMP_BASE]
        if not steps:
            continue
        best = max(steps, key=lambda s: (s.length, s.item))
        cands.append((hi, lo, tot[hi] - tot[lo], best.item, hp, ids[best.item]))
    cands.sort(key=lambda c: (c[0], c[1]))
    cand = pick(ctx, kind, cands[:40], variant)
    if cand is None:
        return skips(kind, variant, "no routed pair with a measurable delay and a straight track to bump")
    hi, lo, s0, _item, _hp, ti = cand
    limit_fs = max(2 * s0, round(MIN_LIMIT_PS * FS))
    entry = {
        "id": f"scratch-delay-{variant}",
        "nets": [hi, lo],
        "max_delay_skew_ps": limit_fs / FS,
    }
    intent = with_entries(ctx, "matched_groups", [entry])
    t = ctx.routing.tracks[ti]
    rate = dm.fs_per_mm(t.layer, t.width)
    if rate is None or rate[0] <= 0:
        return skips(kind, variant, "no delay rate for the bumped track")
    out: list[Result] = []
    for label, f in labels():
        delta = round(f * limit_fs) - s0
        if delta <= 0:
            out.append(D.Skip(kind, variant, label, "the baseline skew already exceeds this magnitude"))
            continue
        two_h = round(delta / rate[0] * 1e6)  # added copper length, nm
        h = two_h // 2
        length = seg_len(t.start, t.end)
        k = length // 4
        ux = (t.end[0] - t.start[0], t.end[1] - t.start[1])
        a1 = (t.start[0] + round(ux[0] * k / length), t.start[1] + round(ux[1] * k / length))
        b1 = (t.end[0] - round(ux[0] * k / length), t.end[1] - round(ux[1] * k / length))
        off = perp_nm(t.start, t.end, h)
        a2, b2 = (a1[0] + off[0], a1[1] + off[1]), (b1[0] + off[0], b1[1] + off[1])
        pts = [t.start, a1, a2, b2, b1, t.end]
        new = [
            Track(
                pts[i], pts[i + 1], t.width, t.layer, t.net, stable_uuid(kind, variant, i + 10 * len(label))
            )
            for i in range(5)
            if pts[i] != pts[i + 1]
        ]
        routing = with_tracks(ctx.routing, replace_index={ti: new})
        out.append(
            D._base_defect(
                ctx, kind, variant, label, f, "TIMING-DELAY", "SOFT", (), (), round(f * limit_fs), limit_fs, "ps",
                routing=routing, intent=intent, reference_intent=intent, nets=(hi, lo),
                note=f"bump of {two_h / 1e6:.3f} mm on {hi} (slower net of the pair), skew limit {limit_fs / FS:g} ps",
            )
        )  # fmt: skip
    return out


def gen_polarity_cross(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "polarity_cross"
    pairs = _nets_of_pairs(ctx)
    series = dp._series(ctx.static)  # pyright: ignore[reportPrivateUsage]
    role: dict[str, tuple[int, str]] = {}
    for i, (p, n) in enumerate(pairs):
        role.setdefault(p, (i, "p"))
        role.setdefault(n, (i, "n"))
    cands: list[tuple[int, int, int, int, str, str]] = []
    for i, (p, n) in enumerate(pairs):
        for u, ru in series.get(p, ()):
            for v, rv in series.get(n, ()):
                a, b = role.get(u), role.get(v)
                if a and b and a[0] == b[0] != i and (a[1], b[1]) == ("p", "n") and ru != rv:
                    cands.append((i, a[0], ru, rv, u, v))
    cand = pick(ctx, kind, sorted(cands)[:40], variant)
    if cand is None:
        return skips(kind, variant, "no two differential pairs joined by two series parts", ["1x"])
    _, _, row_p, row_n, far_p, far_n = cand
    fps = list(ctx.static.footprints)
    for row, old, new in ((row_p, far_p, far_n), (row_n, far_n, far_p)):
        fp: Footprint = fps[row]
        fps[row] = replace(fp, pads=tuple(replace(pd, net=new) if pd.net == old else pd for pd in fp.pads))
    static = replace(ctx.static, footprints=tuple(fps))
    refs = (ctx.static.footprints[row_p].ref, ctx.static.footprints[row_n].ref)
    return [
        D._base_defect(
            ctx, kind, variant, "1x", None, "DIFF-POLARITY", "SOFT", refs, refs, 1, 0, "count",
            static=static, nets=(far_p, far_n),
            note=f"far nets of {refs[0]} and {refs[1]} swapped ({far_p} <-> {far_n})",
        )
    ]  # fmt: skip


def gen_stack_ref_plane(ctx: D.BoardCtx, variant: int) -> list[Result]:
    kind = "stack_ref_plane"
    cm = copper_of(ctx)
    plane = plane_nets(ctx)
    half = Fraction(1, 2)
    cands: list[tuple[str, str, tuple[int, ...]]] = []
    for p, _n in _nets_of_pairs(ctx):
        by_layer: dict[str, int] = {}
        for i in cm.net_tracks(p):
            t = ctx.routing.tracks[i]
            by_layer[t.layer] = by_layer.get(t.layer, 0) + seg_len(t.start, t.end)
        for lay, length in sorted(by_layer.items()):
            li = cm.layer_of(lay)
            if li is None or length < MIN_BUMP_BASE:
                continue
            qual, unk = rc.reference_layers(cm, li, half, plane)
            if qual and not unk:
                cands.append((p, lay, qual))
    cand = pick(ctx, kind, sorted(cands)[:40], variant)
    if cand is None:
        return skips(kind, variant, "no pair routed on a layer with a plane beside it", ["1x"])
    net, lay, qual = cand
    drop = {cm.layers[c] for c in qual}
    zones = tuple(z for z in ctx.routing.zones if not (set(z.layers) & drop and z.net in plane))
    routing = replace(ctx.routing, zones=zones)
    intent = with_entries(
        ctx, "net_classes", [{"id": f"scratch-hs-{variant}", "nets": [net], "kind": "high_speed"}]
    )
    return [
        D._base_defect(
            ctx, kind, variant, "1x", None, "STACK-REF", "SOFT", (), (), 1, 0, "mm",
            routing=routing, intent=intent, reference_intent=intent, nets=(net,),
            note=f"plane zones of {', '.join(sorted(drop))} removed beside {lay}",
        )
    ]  # fmt: skip


GENERATORS_DIGITAL: Final[Mapping[str, Callable[[D.BoardCtx, int], list[Result]]]] = {
    "delay_skew": gen_delay_skew,
    "polarity_cross": gen_polarity_cross,
    "stack_ref_plane": gen_stack_ref_plane,
}

RULE_OF_KIND_DIGITAL: Final[Mapping[str, str]] = {
    "delay_skew": "TIMING-DELAY",
    "polarity_cross": "DIFF-POLARITY",
    "stack_ref_plane": "STACK-REF",
}
