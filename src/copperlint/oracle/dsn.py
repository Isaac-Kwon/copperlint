"""Specctra DSN text from the board model (kicad-cli has no DSN export).

``build_dsn`` is pure and deterministic: the same model gives the same bytes. Lengths are int nm until the
text, where they print as exact decimal micrometres (``(unit um)``, ``(resolution um 1000)``, so one
resolution step is one nm). The DSN y axis points up, so y is negated on output.

Shape of the file:

* ``structure``: one signal layer per copper layer of the stack-up, the board outline as ``boundary``,
  outline holes and rule areas as keepouts, the via padstacks and the default rule.
* ``placement`` / ``library``: one image per component, already in board coordinates and placed at the
  origin unrotated on the front. Pre-transformed images avoid relying on how a router mirrors back-side
  images. Each pad becomes a pin of a shared padstack (identical shapes share one padstack).
* ``network``: one net per net with at least two pins, and one class per net class that is used, with that
  class's width, clearance and via. Nets in ``plane_nets`` are left out (poured planes, not routed).

Limits (stated, not hidden): copper layers are all ``signal``; pad shapes are rect, circle, stadium (oval) or
a polygon (roundrect is a plain rectangle, custom pads their bounding box); drills are not written, except
that a non-plated hole becomes an obstacle disc; zones and existing tracks are not written (the router starts
from the bare placement).

``write_dsn`` is the only place that touches the file system and refuses every path that is not a fresh
separate file (the same guard the placer uses for its board copy).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from copperlint import __version__
from copperlint.core.geometry import pad_abs_angle, pad_center_on_board, pad_polygon_on_board
from copperlint.core.model import BoardStatic, Footprint, Pad, PadKind, PadShape, Placement, Point
from copperlint.oracle.netclasses import DEFAULT_CLASS, NetClassRules, rules_for

_SAFE: Final = re.compile(r"[^A-Za-z0-9_.+@~]")


def um(nm: int) -> str:
    """Exact decimal micrometres of an int nm value: ``12345`` -> ``12.345``, ``-2000`` -> ``-2``."""
    sign = "-" if nm < 0 else ""
    whole, frac = divmod(abs(nm), 1000)
    return f"{sign}{whole}" if frac == 0 else f"{sign}{whole}.{frac:03d}".rstrip("0")


def _q(name: str) -> str:
    return '"' + name.replace('"', "'") + '"'


def _ident(raw: str, taken: set[str], fallback: str) -> str:
    """A token safe unquoted inside ``ref-pin``: unsafe characters become ``_``, duplicates get ``~n``."""
    base = _SAFE.sub("_", raw) or fallback
    out, k = base, 0
    while out in taken:
        k += 1
        out = f"{base}~{k}"
    taken.add(out)
    return out


@dataclass(frozen=True, slots=True)
class DsnPin:
    """One pin as written: where it is (board-local nm), on which copper layers, how big."""

    net: str | None
    comp: str
    pin: str
    at: Point
    layers: tuple[str, ...]
    radius: int
    """Half of the smaller pad dimension: how far a wire end may be from ``at`` and still touch the pad."""

    @property
    def ref(self) -> str:
        return f"{self.comp}-{self.pin}"


@dataclass(frozen=True, slots=True)
class DsnStats:
    layers: int
    components: int
    pins: int
    padstacks: int
    nets: int
    """Nets written to ``network`` (two or more pins, not a plane net)."""
    net_pins: int
    classes: int
    keepouts: int
    via_padstacks: int


@dataclass(frozen=True, slots=True)
class DsnDoc:
    text: str
    stats: DsnStats
    pins: tuple[DsnPin, ...]
    copper_layers: tuple[str, ...]
    nets: tuple[tuple[str, tuple[DsnPin, ...]], ...] = ()
    """The routed nets (name, pins), sorted by name: what ``network`` holds."""


@dataclass(slots=True)
class _Stack:
    names: dict[tuple[str, ...], str]

    def name(self, shapes: tuple[str, ...]) -> str:
        return self.names.setdefault(shapes, f"PS{len(self.names) + 1}")


def _swap(layer: str) -> str:
    if layer.startswith("F."):
        return "B." + layer[2:]
    if layer.startswith("B."):
        return "F." + layer[2:]
    return layer


def _pad_layers(pad: Pad, side: int, copper: tuple[str, ...]) -> tuple[str, ...]:
    out: set[str] = set()
    for layer in pad.layers:
        if layer == "*.Cu":
            out.update(copper)
        elif layer.endswith(".Cu"):
            out.add(_swap(layer) if side else layer)
    return tuple(layer for layer in copper if layer in out)


def _shape_text(pad: Pad, x: int, y: int, rot: int, side: int, layer: str, cx: int, cy: int) -> str:
    """One ``(shape ...)`` in pad-centred DSN coordinates (y up)."""
    w, h = pad.size
    ang = pad_abs_angle(pad.angle, rot, side)
    shape = pad.shape
    if shape is PadShape.CIRCLE or (shape is PadShape.OVAL and w == h):
        return f"(shape (circle {layer} {um(min(w, h))} 0 0))"
    if ang % 90_000 == 0 and shape in (PadShape.RECT, PadShape.ROUNDRECT, PadShape.OVAL):
        if (ang // 90_000) % 2:
            w, h = h, w
        if shape is PadShape.OVAL:
            d = min(w, h)
            half = (max(w, h) - d) // 2
            ex, ey = (half, 0) if w >= h else (0, half)
            return f"(shape (path {layer} {um(d)} {um(-ex)} {um(-ey)} {um(ex)} {um(ey)}))"
        return f"(shape (rect {layer} {um(-(w // 2))} {um(-(h // 2))} {um(w // 2)} {um(h // 2)}))"
    poly = pad_polygon_on_board(pad, x, y, rot, side)
    coords = " ".join(f"{um(int(px) - cx)} {um(-(int(py) - cy))}" for px, py in poly.pts)
    return f"(shape (polygon {layer} 0 {coords}))"


def _outline_path(pts: list[tuple[int, int]]) -> str:
    ring = [*pts, pts[0]]
    return " ".join(f"{um(px)} {um(-py)}" for px, py in ring)


def _component_ids(fps: tuple[Footprint, ...]) -> list[str]:
    taken: set[str] = set()
    return [_ident(fp.ref, taken, "C") for fp in fps]


def build_dsn(
    static: BoardStatic,
    placement: Placement,
    *,
    net_classes: Mapping[str, NetClassRules] | None = None,
    plane_nets: Collection[str] = (),
    name: str = "board",
) -> DsnDoc:
    """DSN text, counts and the pin list for ``placement``. Pure and deterministic."""
    classes = dict(net_classes) if net_classes else {DEFAULT_CLASS: NetClassRules()}
    copper = static.stackup.copper_layers or ("F.Cu", "B.Cu")
    planes = frozenset(plane_nets)
    fps = static.footprints
    comp_ids = _component_ids(fps)
    stack = _Stack({})
    images: list[str] = []
    pins: list[DsnPin] = []
    for i, fp in enumerate(fps):
        x, y, rot, side = (
            int(placement.x[i]),
            int(placement.y[i]),
            int(placement.rot[i]),
            int(placement.side[i]),
        )
        comp = comp_ids[i]
        taken: set[str] = set()
        pin_lines: list[str] = []
        for k, pad in enumerate(fp.pads):
            cx, cy = pad_center_on_board(pad, x, y, rot, side)
            if pad.kind is PadKind.NPTH:
                if pad.drill is None:
                    continue
                d = max(pad.drill)
                layers = copper
                shapes = tuple(f"(shape (circle {layer} {um(d)} 0 0))" for layer in layers)
                radius = d // 2
            else:
                layers = _pad_layers(pad, side, copper)
                if not layers:
                    continue
                shapes = tuple(_shape_text(pad, x, y, rot, side, layer, cx, cy) for layer in layers)
                radius = min(pad.size) // 2
            ps = stack.name(shapes)
            pid = _ident(pad.number, taken, f"P{k + 1}") if pad.number else _ident(f"N{k + 1}", taken, "N")
            net = pad.net if pad.kind is not PadKind.NPTH else None
            pin_lines.append(f"      (pin {ps} {pid} {um(cx)} {um(-cy)})")
            pins.append(DsnPin(net, comp, pid, (cx, cy), layers, radius))
        if pin_lines:
            images.append(f"    (image {_q('IMG_' + comp)}\n" + "\n".join(pin_lines) + "\n    )")

    by_net: dict[str, list[DsnPin]] = defaultdict(list)
    for p in pins:
        if p.net is not None and p.net not in planes:
            by_net[p.net].append(p)
    routed = {
        n: sorted(ps, key=lambda p: (p.comp, p.pin)) for n, ps in sorted(by_net.items()) if len(ps) >= 2
    }
    net_class_of = {n.name: n.net_class for n in static.nets}

    default = rules_for(classes, DEFAULT_CLASS)
    used: dict[str, list[str]] = defaultdict(list)
    for n in routed:
        used[net_class_of.get(n, DEFAULT_CLASS)].append(n)
    via_defs: dict[str, NetClassRules] = {}

    def via_name(r: NetClassRules) -> str:
        nm = f"Via_{um(r.via_diameter)}_{um(r.via_drill)}_um"
        via_defs.setdefault(nm, r)
        return nm

    via_name(default)
    class_lines: list[str] = []
    for cname in sorted(used):
        r = rules_for(classes, cname)
        members = " ".join(_q(n) for n in used[cname])
        class_lines.append(
            f"    (class {_q(cname)} {members}\n"
            f"      (circuit (use_via {_q(via_name(r))}))\n"
            f"      (rule (width {um(r.track_width)}) (clearance {um(r.clearance)}))\n    )"
        )

    keepouts: list[str] = []
    for hi, hole in enumerate(placement.outline.holes):
        ring = _outline_path([(int(a), int(b)) for a, b in hole.pts])
        for layer in copper:
            keepouts.append(f'    (keepout "hole{hi + 1}" (polygon {layer} 0 {ring}))')
    for area in static.rule_areas:
        kinds = [k for k in ("tracks", "copperpour") if k in area.forbids]
        want_via = "vias" in area.forbids
        if not kinds and not want_via:
            continue
        ring = _outline_path([(int(a), int(b)) for a, b in area.polygon.pts])
        layers = [layer for layer in copper if layer in area.layers or "*.Cu" in area.layers]
        for layer in layers:
            if kinds:
                keepouts.append(f"    (keepout {_q(area.name)} (polygon {layer} 0 {ring}))")
            if want_via:
                keepouts.append(f"    (via_keepout {_q(area.name)} (polygon {layer} 0 {ring}))")

    lines: list[str] = [
        f"(pcb {_q(name)}",
        "  (parser",
        '    (string_quote ")',
        "    (space_in_quoted_tokens on)",
        '    (host_cad "copperlint")',
        f"    (host_version {_q(__version__)})",
        "  )",
        "  (resolution um 1000)",
        "  (unit um)",
        "  (structure",
    ]
    for li, layer in enumerate(copper):
        lines.append(f"    (layer {layer} (type signal) (property (index {li})))")
    outer = [(int(a), int(b)) for a, b in placement.outline.outer.pts]
    lines.append(f"    (boundary (path pcb 0 {_outline_path(outer)}))")
    lines.extend(keepouts)
    lines.append("    (via " + " ".join(_q(v) for v in via_defs) + ")")
    lines.append(f"    (rule (width {um(default.track_width)}) (clearance {um(default.clearance)}))")
    lines.append("  )")
    lines.append("  (placement")
    comps_with_pins = {p.comp for p in pins}
    for i in range(len(fps)):
        if comp_ids[i] in comps_with_pins:
            lines.append(f"    (component {_q('IMG_' + comp_ids[i])}")
            lines.append(f"      (place {_q(comp_ids[i])} 0 0 front 0)")
            lines.append("    )")
    lines.append("  )")
    lines.append("  (library")
    lines.extend(images)
    for shapes, psname in sorted(stack.names.items(), key=lambda kv: int(kv[1][2:])):
        lines.append(f"    (padstack {psname}")
        lines.extend(f"      {s}" for s in shapes)
        lines.append("      (attach off)")
        lines.append("    )")
    for vname, r in via_defs.items():
        lines.append(f"    (padstack {_q(vname)}")
        lines.extend(f"      (shape (circle {layer} {um(r.via_diameter)} 0 0))" for layer in copper)
        lines.append("      (attach off)")
        lines.append("    )")
    lines.append("  )")
    lines.append("  (network")
    for n, ps in routed.items():
        lines.append(f"    (net {_q(n)}")
        lines.append("      (pins " + " ".join(p.ref for p in ps) + ")")
        lines.append("    )")
    lines.extend(class_lines)
    lines.append("  )")
    lines.append("  (wiring)")
    lines.append(")")
    text = "\n".join(lines) + "\n"
    stats = DsnStats(
        layers=len(copper),
        components=len(comps_with_pins),
        pins=len(pins),
        padstacks=len(stack.names),
        nets=len(routed),
        net_pins=sum(len(v) for v in routed.values()),
        classes=len(class_lines),
        keepouts=len(keepouts),
        via_padstacks=len(via_defs),
    )
    return DsnDoc(text, stats, tuple(pins), tuple(copper), tuple((n, tuple(ps)) for n, ps in routed.items()))


def write_dsn(board: Path, out: Path, doc: DsnDoc, *, overwrite_copy: bool = False) -> Path:
    """Write ``doc`` to ``out`` after the output-path guard (never the board, never a private folder)."""
    from copperlint.placing import check_output_path

    if out.suffix.lower() != ".dsn":
        raise ValueError("a DSN file must end in .dsn")
    check_output_path(board, out, overwrite_copy)
    out.write_bytes(doc.text.encode("utf-8"))
    return out
