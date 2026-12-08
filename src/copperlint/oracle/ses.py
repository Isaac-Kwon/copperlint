"""Read a Specctra session (the router's result) and measure it against the DSN that was routed.

Reported: vias, wire length, and connection completion. Completion does not trust the router's own count:
for every routed net the pins are joined through the session's wires and vias (wire ends meet on a layer
or at a via; a wire end touches a pin when it is within the pad radius on a pad layer) and
``connected = pins - components`` is summed over nets against ``pins - 1``.

Assumption (unverified against a real router run): session coordinates are in the unit the file declares
(``(resolution um N)`` means micrometres, as in the DSN written by ``build_dsn``), y up.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from copperlint.io.kicad_file.sexpr import SExprError, lists, parse
from copperlint.io.kicad_file.sexpr import head as sx_head
from copperlint.oracle.dsn import DsnDoc, DsnPin

_UNIT_NM = {"um": 1000, "mm": 1_000_000, "mil": 25_400, "inch": 25_400_000, "cm": 10_000_000}


class SesError(ValueError):
    """The session text is not a usable Specctra session."""


@dataclass(frozen=True, slots=True)
class SesResult:
    nets_in_session: int
    vias: int
    length_nm: int
    wires: int
    nets: int
    """Nets that needed routing (two or more pins)."""
    connections: int
    """Sum of ``pins - 1`` over those nets."""
    connected: int
    complete_nets: int

    @property
    def completion_pct(self) -> float:
        return 100.0 if self.connections == 0 else round(100.0 * self.connected / self.connections, 2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "completion_pct": self.completion_pct,
            "connections": self.connections,
            "connected": self.connected,
            "nets": self.nets,
            "complete_nets": self.complete_nets,
            "vias": self.vias,
            "wires": self.wires,
            "length_mm": self.length_nm / 1_000_000,
        }


class _Dsu:
    def __init__(self) -> None:
        self.p: dict[Any, Any] = {}

    def find(self, a: Any) -> Any:
        self.p.setdefault(a, a)
        root = a
        while self.p[root] != root:
            root = self.p[root]
        while self.p[a] != root:
            self.p[a], a = root, self.p[a]
        return root

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb, key=repr)] = min(ra, rb, key=repr)


def _num(tok: Any) -> float:
    try:
        return float(tok)
    except (TypeError, ValueError) as exc:
        raise SesError(f"not a number: {tok!r}") from exc


def _scale(routes: list[Any]) -> int:
    for r in lists(routes, "resolution"):
        if len(r) >= 2 and str(r[1]) in _UNIT_NM:
            return _UNIT_NM[str(r[1])]
    return 1000


def measure(ses_text: str, doc: DsnDoc) -> SesResult:
    """Parse ``ses_text`` and measure it against the pins of ``doc``."""
    try:
        root = parse(ses_text)
    except SExprError as exc:
        raise SesError(str(exc)) from exc
    if not root or sx_head(root) != "session":
        raise SesError("not a session file")
    routes = next(iter(lists(root, "routes")), None)
    if routes is None:
        raise SesError("session has no routes section")
    unit = _scale(routes)
    out = next(iter(lists(routes, "network_out")), None)
    wires: dict[str, list[tuple[str, list[tuple[int, int]]]]] = defaultdict(list)
    vias: dict[str, list[tuple[int, int]]] = defaultdict(list)
    n_wires = n_vias = length = 0
    nets_seen = 0
    for net in lists(out, "net") if out is not None else ():
        name = str(net[1]) if len(net) > 1 else ""
        nets_seen += 1
        for w in lists(net, "wire"):
            for path in lists(w, "path"):
                layer = str(path[1])
                nums = [_num(t) for t in path[3:]]
                pts = [
                    (round(nums[k] * unit), -round(nums[k + 1] * unit)) for k in range(0, len(nums) - 1, 2)
                ]
                if len(pts) < 2:
                    continue
                n_wires += 1
                wires[name].append((layer, pts))
                for a, b in zip(pts, pts[1:], strict=False):
                    length += math.isqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2)
        for v in lists(net, "via"):
            if len(v) >= 4:
                n_vias += 1
                vias[name].append((round(_num(v[2]) * unit), -round(_num(v[3]) * unit)))

    connections = connected = complete = 0
    for name, pins in doc.nets:
        need = len(pins) - 1
        connections += need
        dsu = _Dsu()
        for k in range(len(pins)):
            dsu.find(("pin", k))
        for layer, pts in wires.get(name, ()):
            for a, b in zip(pts, pts[1:], strict=False):
                dsu.union((layer, a), (layer, b))
        for at in vias.get(name, ()):
            for layer in doc.copper_layers:
                dsu.union(("via", at), (layer, at))
        verts = [node for node in dsu.p if node[0] in doc.copper_layers]
        for k, pin in enumerate(pins):
            for node in verts:
                if node[0] in pin.layers and _touches(pin, node[1]):
                    dsu.union(("pin", k), node)
        comps = len({dsu.find(("pin", k)) for k in range(len(pins))})
        connected += len(pins) - comps
        complete += comps == 1
    return SesResult(nets_seen, n_vias, length, n_wires, len(doc.nets), connections, connected, complete)


def _touches(pin: DsnPin, pt: tuple[int, int]) -> bool:
    dx, dy = pin.at[0] - pt[0], pin.at[1] - pt[1]
    return dx * dx + dy * dy <= pin.radius * pin.radius + 4_000_000  # 2 um slack for rounding


_LOG_PATTERNS = {
    "unrouted": re.compile(r"(\d+)\s+unrouted", re.IGNORECASE),
    "vias": re.compile(r"(\d+)\s+vias?\b", re.IGNORECASE),
}


def parse_log(text: str) -> dict[str, int]:
    """Best-effort numbers from the router's console log (last match of each pattern wins)."""
    found: dict[str, int] = {}
    for key, rx in _LOG_PATTERNS.items():
        hits = rx.findall(text)
        if hits:
            found[key] = int(hits[-1])
    return found
