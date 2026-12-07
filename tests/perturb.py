"""Perturbation helpers and invariant checks for lint rules.

Whole-board transforms (translate, rotate 90 degrees, mirror), moving one uninvolved part, and renaming
references all work on the in-memory model, so any board (fixture or synthetic) can be perturbed.

A rule declares which perturbations leave its findings unchanged with a class attribute::

    invariants = frozenset({"translation", "rename", "local"})

Kinds: ``translation`` (whole board shifted), ``rotation90`` (whole board turned 90 degrees),
``mirror`` (whole board mirrored left to right), ``rename`` (references renamed, symbol paths kept),
``local`` (one part that appears in none of the rule's findings is moved far away: findings that do not
involve it stay the same). A rule without the attribute is only expected to be translation and rename
invariant.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Mapping
from typing import Any, Final

import numpy as np

from copperlint.core.model import (
    BoardStatic,
    FilledPolygon,
    Footprint,
    Outline,
    Pad,
    Placement,
    Point,
    Polygon,
    Routing,
)
from copperlint.pipeline import lint_model
from copperlint.rules.base import Rule
from copperlint.rules.registry import RuleSet

ALL_KINDS: Final = frozenset({"translation", "rotation90", "mirror", "rename", "local"})
DEFAULT_INVARIANTS: Final = frozenset({"translation", "rename"})
TRANSLATION: Final[Point] = (12_345_678, -7_654_321)
FAR_MARGIN: Final = 100_000_000
QUARTER_TURN: Final = 90_000
FULL_TURN: Final = 360_000
FIXED_TIME: Final = "2026-01-01T00:00:00Z"

Model = tuple[BoardStatic, Placement, Routing]
PointMap = Callable[[int, int], tuple[int, int]]


def invariants_of(rule: Rule) -> frozenset[str]:
    declared: Any = getattr(rule, "invariants", DEFAULT_INVARIANTS)
    kinds = frozenset(declared)
    unknown = kinds - ALL_KINDS
    if unknown:
        raise ValueError(f"{rule.id}: unknown invariant kinds {sorted(unknown)}")
    return kinds


# --------------------------------------------------------------------------- generic mapping


def _poly(poly: Polygon, f: PointMap) -> Polygon:
    return Polygon(np.array([f(int(x), int(y)) for x, y in poly.pts], dtype=np.int64))


def _pt(p: Point, f: PointMap) -> Point:
    return f(int(p[0]), int(p[1]))


def _map_routing(routing: Routing, f: PointMap) -> Routing:
    return Routing(
        tracks=tuple(
            dataclasses.replace(t, start=_pt(t.start, f), end=_pt(t.end, f)) for t in routing.tracks
        ),
        arcs=tuple(
            dataclasses.replace(a, start=_pt(a.start, f), mid=_pt(a.mid, f), end=_pt(a.end, f))
            for a in routing.arcs
        ),
        vias=tuple(dataclasses.replace(v, at=_pt(v.at, f)) for v in routing.vias),
        zones=tuple(
            dataclasses.replace(
                z,
                outline=_poly(z.outline, f),
                filled=tuple(FilledPolygon(fp.layer, _poly(fp.polygon, f)) for fp in z.filled),
            )
            for z in routing.zones
        ),
    )


def _map_static_world(static: BoardStatic, f: PointMap) -> BoardStatic:
    areas = tuple(dataclasses.replace(a, polygon=_poly(a.polygon, f)) for a in static.rule_areas)
    return dataclasses.replace(static, rule_areas=areas)


def _map_outline(outline: Outline, f: PointMap) -> Outline:
    return Outline(_poly(outline.outer, f), tuple(_poly(h, f) for h in outline.holes))


def _placement(p: Placement, x: Any, y: Any, rot: Any, outline: Outline) -> Placement:
    return Placement(
        x=np.asarray(x, dtype=np.int64),
        y=np.asarray(y, dtype=np.int64),
        rot=np.asarray(rot, dtype=np.int64) % FULL_TURN,
        side=p.side,
        locked=p.locked,
        outline=outline,
    )


# --------------------------------------------------------------------------- whole-board transforms


def translate(model: Model, dx: int = TRANSLATION[0], dy: int = TRANSLATION[1]) -> Model:
    static, placement, routing = model

    def f(x: int, y: int) -> tuple[int, int]:
        return (x + dx, y + dy)

    return (
        _map_static_world(static, f),
        _placement(
            placement, placement.x + dx, placement.y + dy, placement.rot, _map_outline(placement.outline, f)
        ),
        _map_routing(routing, f),
    )


def rotate90(model: Model) -> Model:
    """Turn the whole board by the same quarter turn the geometry kernel's ``rotate`` uses:
    ``(x, y) -> (y, -x)``, and every footprint's rotation increases by 90 degrees."""
    static, placement, routing = model

    def f(x: int, y: int) -> tuple[int, int]:
        return (y, -x)

    return (
        _map_static_world(static, f),
        _placement(
            placement,
            placement.y,
            -placement.x,
            placement.rot + QUARTER_TURN,
            _map_outline(placement.outline, f),
        ),
        _map_routing(routing, f),
    )


def _mirror_pad(pad: Pad) -> Pad:
    return dataclasses.replace(
        pad,
        at=(-pad.at[0], pad.at[1]),
        angle=(-pad.angle) % FULL_TURN,
        primitives=tuple(_poly(p, _mirror_xy) for p in pad.primitives),
    )


def _mirror_xy(x: int, y: int) -> tuple[int, int]:
    return (-x, y)


def _mirror_footprint(fp: Footprint) -> Footprint:
    return dataclasses.replace(
        fp,
        pads=tuple(_mirror_pad(p) for p in fp.pads),
        courtyard_mount=tuple(_poly(p, _mirror_xy) for p in fp.courtyard_mount),
        courtyard_opposite=tuple(_poly(p, _mirror_xy) for p in fp.courtyard_opposite),
    )


def mirror(model: Model) -> Model:
    """Mirror the whole board left to right (``x -> -x``). Footprint geometry is mirrored in its own frame
    and its rotation negated, so parts stay on their side and the world geometry is the mirror image."""
    static, placement, routing = model
    static = _map_static_world(static, _mirror_xy)
    static = dataclasses.replace(static, footprints=tuple(_mirror_footprint(fp) for fp in static.footprints))
    return (
        static,
        _placement(
            placement, -placement.x, placement.y, -placement.rot, _map_outline(placement.outline, _mirror_xy)
        ),
        _map_routing(routing, _mirror_xy),
    )


# --------------------------------------------------------------------------- part-level perturbations

_REF_RE = re.compile(r"^([A-Za-z_]*)(\d*)(.*)$")


def renamed_ref(ref: str) -> str:
    """Same letters, a different number: ``C10`` becomes ``C1010``; a ref without digits gets ``1``."""
    m = _REF_RE.match(ref)
    assert m
    prefix, digits, rest = m.groups()
    number = int(digits) + 1000 if digits else 1
    return f"{prefix}{number}{rest}"


def rename_refs(model: Model) -> tuple[Model, dict[str, str]]:
    """Rename every reference (symbol paths and uuids stay). Returns the model and ``old -> new``."""
    static, placement, routing = model
    mapping: dict[str, str] = {}
    fps: list[Footprint] = []
    for fp in static.footprints:
        new = renamed_ref(fp.ref)
        mapping[fp.ref] = new
        fps.append(dataclasses.replace(fp, ref=new))
    return (dataclasses.replace(static, footprints=tuple(fps)), placement, routing), mapping


def move_part(model: Model, row: int, x: int, y: int) -> Model:
    static, placement, routing = model
    return static, placement.with_pose(row, x=x, y=y), routing


def move_far(model: Model, row: int) -> Model:
    """Move one part well beyond the right edge of everything else, same side and rotation."""
    _, placement, _ = model
    far_x = int(placement.x.max()) + FAR_MARGIN + int(np.abs(placement.outline.outer.pts[:, 0]).max())
    return move_part(model, row, far_x, int(placement.y[row]))


def uninvolved_row(model: Model, report: Mapping[str, Any], rule_id: str) -> int | None:
    """First footprint row (in key order) that no violation of the rule names, else None."""
    static = model[0]
    involved: set[str] = set()
    for v in report["body"]["violations"]:
        if v["rule"] == rule_id:
            involved.update(v["ids"])
    for i, fp in enumerate(static.footprints):
        if fp.key not in involved and not model[1].locked[i]:
            return i
    return None


# --------------------------------------------------------------------------- comparison


def run(model: Model, ruleset: RuleSet, **kw: Any) -> dict[str, Any]:
    kw.setdefault("generated_at", FIXED_TIME)
    return lint_model(*model, ruleset=ruleset, **kw)["body"]


def rule_rows(body: Mapping[str, Any], rule_id: str) -> dict[str, dict[str, Any]]:
    """Violations of one rule by id, without the display-only fields (refs, pins, hint, fix)."""
    out: dict[str, dict[str, Any]] = {}
    for v in body["violations"]:
        if v["rule"] == rule_id:
            row = {k: val for k, val in v.items() if k not in ("refs", "pins", "hint", "fix")}
            out[v["id"]] = row
    return out


def _close(a: Any, b: Any, tol: float) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, (int, float)):
        return bool(a == b)
    return abs(float(a) - float(b)) <= tol


def _same_row(a: Mapping[str, Any], b: Mapping[str, Any], tol: float, at: PointMap | None) -> str | None:
    """None when equal, else the name of the first differing field. ``at`` maps a's position (nm) to b's."""
    if set(a) != set(b):
        return f"fields {sorted(set(a) ^ set(b))}"
    for k in sorted(a):
        if k == "at_mm":
            ax, ay = (round(float(c) * 1e6) for c in a[k])
            ex, ey = at(ax, ay) if at else (ax, ay)
            bx, by = (round(float(c) * 1e6) for c in b[k])
            if abs(ex - bx) > tol * 1e6 or abs(ey - by) > tol * 1e6:
                return k
        elif not _close(a[k], b[k], tol):
            return k
    return None


def compare_rule(
    rule_id: str,
    base: Mapping[str, Any],
    other: Mapping[str, Any],
    *,
    tol: float = 0.0,
    at: PointMap | None = None,
    skip_ids: frozenset[str] = frozenset(),
    skip_keys: frozenset[str] = frozenset(),
) -> list[str]:
    """Differences between two report bodies for one rule; empty when the findings agree.

    ``tol`` is in mm (and absolute on costs). ``skip_keys`` drops findings that involve those components
    (component keys) from both sides. ``skip_ids`` drops findings by violation id.
    """
    a = {k: v for k, v in rule_rows(base, rule_id).items() if k not in skip_ids}
    b = {k: v for k, v in rule_rows(other, rule_id).items() if k not in skip_ids}
    if skip_keys:
        a = {k: v for k, v in a.items() if not skip_keys & set(v["ids"])}
        b = {k: v for k, v in b.items() if not skip_keys & set(v["ids"])}
    problems: list[str] = []
    for vid in sorted(set(a) ^ set(b)):
        problems.append(f"{vid}: only in {'base' if vid in a else 'perturbed'}")
    for vid in sorted(set(a) & set(b)):
        diff = _same_row(a[vid], b[vid], tol, at)
        if diff:
            problems.append(f"{vid}: {diff} differs ({a[vid].get(diff)} vs {b[vid].get(diff)})")
    return problems


ROT_TOL_MM: Final = 0.001
"""Rotation and mirror re-round every corner once: agree within 1 micrometre."""


def check_invariants(model: Model, ruleset: RuleSet, rule: Rule, **kw: Any) -> list[str]:
    """Apply every perturbation the rule declares and return the problems found (empty list: all hold)."""
    kinds = invariants_of(rule)
    base = run(model, ruleset, **kw)
    status = base["ruleset"]["rules"][rule.id].get("status")
    if status != "ran":
        return []
    problems: list[str] = []

    def fail(kind: str, items: list[str]) -> None:
        problems.extend(f"{kind}: {p}" for p in items)

    if "translation" in kinds:
        t = run(translate(model), ruleset, **kw)
        dx, dy = TRANSLATION
        fail("translation", compare_rule(rule.id, base, t, at=lambda x, y: (x + dx, y + dy)))
    if "rotation90" in kinds:
        t = run(rotate90(model), ruleset, **kw)
        fail("rotation90", compare_rule(rule.id, base, t, tol=ROT_TOL_MM, at=lambda x, y: (y, -x)))
    if "mirror" in kinds:
        t = run(mirror(model), ruleset, **kw)
        fail("mirror", compare_rule(rule.id, base, t, tol=ROT_TOL_MM, at=lambda x, y: (-x, y)))
    if "rename" in kinds:
        renamed, _ = rename_refs(model)
        t = run(renamed, ruleset, **kw)
        fail("rename", compare_rule(rule.id, base, t))
    if "local" in kinds:
        row = uninvolved_row(model, {"body": base}, rule.id)
        if row is not None:
            key = model[0].footprints[row].key
            t = run(move_far(model, row), ruleset, **kw)
            fail("local", compare_rule(rule.id, base, t, skip_keys=frozenset({key})))
    return problems
