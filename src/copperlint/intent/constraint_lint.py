"""Intent linter findings about ``constraints`` entries.

* ``constraint-field`` (error): a field the kind does not take, a combination the kind does not allow
  (``side`` and ``same_side_as`` together, ``min_mm`` above ``max_mm``, a polygon without area, ...), or a
  pair of pins that are not on one net.
* ``unknown-net`` (as for the other sections): the ``net`` of an entry is not on the board.
* ``primitive-duplicates-rule`` (error, blocks approval): the entry repeats what a named rule already judges.
  The message names the rule and the ``limits`` entry (or the intent section) to use instead.
* ``primitive-redundant`` (information): a constraint that is allowed but says what the intent already says:
  ``CON-SIDE`` with ``side: top`` on a board that assembles on one side only, and ``CON-SPREAD`` over the
  parts of an approved ``groups`` entry (the group is judged relative to the room its parts need, the
  constraint by an absolute size, so both may stay).

Pure. Tokens are compared by resolved identity, so an alias and a reference designator for one part are one
part. Checks that need the board (nets, pins, rule areas, facts) are skipped without one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, cast

import numpy as np

from copperlint.core.geometry import segments_cross
from copperlint.core.model import BoardStatic, Polygon
from copperlint.core.units import mm_to_nm
from copperlint.intent.entries import EntryRef, Finding, as_list, as_map

CONSTRAINT_KINDS: Final = (
    "CON-DIST",
    "CON-REGION",
    "CON-SIDE",
    "CON-ORIENT",
    "CON-SPREAD",
    "CON-NET-LEN",
    "CON-NET-VIAS",
)

_COMMON: Final = frozenset({"id", "kind", "purpose", "provenance", "status", "note", "citations", "bound"})
_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    "CON-DIST": frozenset({"a", "b", "max_mm", "min_mm", "measure"}),
    "CON-REGION": frozenset({"components", "mode", "polygon_mm", "frame", "basis", "tol_mm", "relative_to"}),
    "CON-SIDE": frozenset({"components", "side", "same_side_as"}),
    "CON-ORIENT": frozenset({"components", "allowed_rot_deg", "relative_to", "delta_deg", "tol_deg"}),
    "CON-SPREAD": frozenset({"components", "max_extent_mm"}),
    "CON-NET-LEN": frozenset({"net", "from", "to", "max_length_mm", "stage"}),
    "CON-NET-VIAS": frozenset({"net", "max_vias"}),
}

CONSTRAINT_FIELDS: Final = _FIELDS
"""Fields each constraint kind takes besides the common entry fields (public view of the table above)."""


class Names:
    """What the linter can tell about tokens and the board; supplied by the caller."""

    def __init__(
        self,
        static: BoardStatic | None,
        identity: Callable[[str], str],
        row: Callable[[str], int | None],
        facts: Callable[[], Mapping[str, Any]],
        soft: Callable[[EntryRef], str],
    ) -> None:
        self.static = static
        self.identity = identity
        self.row = row
        self.facts = facts
        self.soft = soft


def _part(token: object) -> str:
    return str(token).partition(".")[0]


def _pin(token: object) -> str | None:
    text = str(token)
    return text.partition(".")[2] if "." in text else None


def _polygon_simple(pts: Sequence[Sequence[float]]) -> bool:
    """True when the polygon has area and no two edges cross (touching neighbours are fine)."""
    n = len(pts)
    p = [(round(float(x) * 1e6), round(float(y) * 1e6)) for x, y in pts]
    if sum(p[i][0] * p[(i + 1) % n][1] - p[(i + 1) % n][0] * p[i][1] for i in range(n)) == 0:
        return False
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            if segments_cross(p[i], p[(i + 1) % n], p[j], p[(j + 1) % n]):
                return False
    return True


def _shape(pts: Sequence[Sequence[float]]) -> frozenset[tuple[int, int]]:
    return frozenset((round(float(x) * 1e6), round(float(y) * 1e6)) for x, y in pts)


def constraint_findings(entries: Sequence[EntryRef], doc: Mapping[str, Any], names: Names) -> list[Finding]:
    mine = [e for e in entries if e.kind == "constraints" and e.entry.get("kind") in CONSTRAINT_KINDS]
    out: list[Finding] = []
    if not mine:
        return out
    ctx = _Ctx(doc, names, out)
    for e in mine:
        ctx.fields(e)
        ctx.nets(e)
        ctx.duplicates(e)
    return out


class _Ctx:
    def __init__(self, doc: Mapping[str, Any], names: Names, out: list[Finding]) -> None:
        self.doc = doc
        self.n = names
        self.out = out

    def approved(self, section: str) -> list[Mapping[str, Any]]:
        return [as_map(x) for x in as_list(self.doc.get(section)) if as_map(x).get("status") == "approved"]

    @staticmethod
    def _nothing(_e: EntryRef) -> None:
        return None

    def add(self, sev: str, code: str, e: EntryRef, path: str, msg: str) -> None:
        self.out.append(Finding(cast("Any", sev), code, f"{e.path}{path}", msg, e.ref))

    # ---- fields
    def fields(self, e: EntryRef) -> None:
        d, kind = e.entry, str(e.entry.get("kind"))
        for k in sorted(set(d) - _COMMON - _FIELDS[kind]):
            self.add("error", "constraint-field", e, f".{k}", f"{kind} takes no field {k!r}")
        table: dict[str, Callable[[EntryRef], None]] = {
            "CON-DIST": self._dist,
            "CON-REGION": self._region,
            "CON-SIDE": self._side,
            "CON-ORIENT": self._orient,
            "CON-SPREAD": self._spread,
            "CON-NET-LEN": self._net_len,
            "CON-NET-VIAS": self._nothing,
        }
        table[kind](e)

    def _dist(self, e: EntryRef) -> None:
        d = e.entry
        hi, lo = d.get("max_mm"), d.get("min_mm")
        if isinstance(hi, (int, float)) and isinstance(lo, (int, float)) and lo > hi:
            self.add("error", "constraint-field", e, ".min_mm", "min_mm is larger than max_mm")
        a, b = d.get("a"), d.get("b")
        if (
            isinstance(a, str)
            and isinstance(b, str)
            and self.n.identity(_part(a)) == self.n.identity(_part(b))
        ):
            self.add("error", "constraint-field", e, ".b", "a and b are the same part")

    def _region(self, e: EntryRef) -> None:
        d = e.entry
        frame = d.get("frame", "board")
        if frame == "part" and "relative_to" not in d:
            self.add("error", "constraint-field", e, ".relative_to", "frame part needs relative_to")
        if frame == "board" and "relative_to" in d:
            self.add(
                "error", "constraint-field", e, ".relative_to", "relative_to is used with frame: part only"
            )
        pts = as_list(d.get("polygon_mm"))
        if len(pts) >= 3 and not _polygon_simple(pts):
            self.add(
                "error", "constraint-field", e, ".polygon_mm", "the polygon has no area or crosses itself"
            )

    def _side(self, e: EntryRef) -> None:
        d = e.entry
        if ("side" in d) == ("same_side_as" in d):
            self.add("error", "constraint-field", e, "", "give exactly one of side and same_side_as")

    def _orient(self, e: EntryRef) -> None:
        d = e.entry
        rel = "relative_to" in d or "delta_deg" in d
        if rel and not ("relative_to" in d and "delta_deg" in d):
            self.add("error", "constraint-field", e, "", "relative_to and delta_deg go together")
        if rel and "allowed_rot_deg" in d:
            self.add(
                "error",
                "constraint-field",
                e,
                "",
                "give allowed_rot_deg or relative_to with delta_deg, not both",
            )
        if not rel and "allowed_rot_deg" not in d:
            self.add(
                "error", "constraint-field", e, "", "give allowed_rot_deg, or relative_to with delta_deg"
            )

    def _spread(self, e: EntryRef) -> None:
        comps = [str(c) for c in as_list(e.entry.get("components"))]
        if "*" in comps:
            self.add(
                "error", "constraint-field", e, ".components", "CON-SPREAD names its parts; * is not allowed"
            )
        elif len({self.n.identity(c) for c in comps}) < 2:
            self.add("error", "constraint-field", e, ".components", "needs at least two different parts")

    def _net_len(self, e: EntryRef) -> None:
        d = e.entry
        if ("from" in d) != ("to" in d):
            self.add("error", "constraint-field", e, "", "from and to go together")
        elif "from" not in d and "net" not in d:
            self.add("error", "constraint-field", e, "", "give net, or from and to")

    # ---- nets
    def nets(self, e: EntryRef) -> None:
        static = self.n.static
        if static is None:
            return
        d = e.entry
        if isinstance(d.get("net"), str) and d["net"] not in static.net_index:
            self.add(self.n.soft(e), "unknown-net", e, ".net", f"no net named {d['net']} on the board")
        if "from" in d and "to" in d:
            nets: list[set[str | None]] = []
            for k in ("from", "to"):
                row = self.n.row(_part(d[k]))
                pin = _pin(d[k])
                if row is None or pin is None:
                    return
                fp = static.footprints[row]
                pads = [p for p in fp.pads if p.number == pin] or [p for p in fp.pads if p.pinfunction == pin]
                if not pads:
                    return
                nets.append({p.net for p in pads})
            if len(nets[0] | nets[1]) != 1 or None in nets[0] | nets[1]:
                self.add("error", "constraint-field", e, "", "from and to are not pins of one net")
            elif isinstance(d.get("net"), str) and d["net"] not in nets[0]:
                self.add("error", "constraint-field", e, ".net", "net is not the net of from and to")

    # ---- duplicates
    def dup(self, e: EntryRef, rule: str, use: str) -> None:
        self.add(
            "error",
            "primitive-duplicates-rule",
            e,
            "",
            f"{e.entry.get('kind')} repeats {rule}: {use}",
        )

    def duplicates(self, e: EntryRef) -> None:
        kind = str(e.entry.get("kind"))
        table: dict[str, Callable[[EntryRef], None]] = {
            "CON-DIST": self._dup_dist,
            "CON-REGION": self._dup_region,
            "CON-SIDE": self._redundant_side,
            "CON-ORIENT": self._dup_orient,
            "CON-SPREAD": self._redundant_spread,
            "CON-NET-LEN": self._dup_net_len,
            "CON-NET-VIAS": self._nothing,
        }
        table[kind](e)

    def _dup_dist(self, e: EntryRef) -> None:
        d = e.entry
        a, b = d.get("a"), d.get("b")
        if not isinstance(a, str) or not isinstance(b, str):
            return
        ia, ib = self.n.identity(_part(a)), self.n.identity(_part(b))
        for pr in self.approved("proximity_rules"):
            comp, target = str(pr.get("component")), as_map(pr.get("target")).get("ref")
            if target is not None and {self.n.identity(comp), self.n.identity(str(target))} == {ia, ib}:
                self.dup(
                    e,
                    str(pr.get("rule")),
                    f"an approved proximity_rules entry covers this pair; set its distance with a limits "
                    f"entry "
                    f"(rule {pr.get('rule')}, param max_distance_mm, on pair [{a}, {b}])",
                )
                return
        static = self.n.static
        if static is None:
            return
        rows = (self.n.row(_part(a)), self.n.row(_part(b)))
        if None in rows:
            return
        ids = [static.footprints[r].key for r in rows if r is not None]
        facts = self.n.facts()
        ends = ((ids[0], a, ids[1], b), (ids[1], b, ids[0], a))
        for x_id, _x, y_id, y in ends:
            pin = _pin(y)
            for cand in as_list(facts.get("decap_candidates")):
                c = as_map(cand)
                if as_map(c.get("component")).get("id") != x_id or c.get("class") not in ("decap", "bulk"):
                    continue
                for p in as_list(c.get("pins")):
                    pm = as_map(p)
                    if pm.get("id") == y_id and (
                        pin is None or pin in (pm.get("pad"), pm.get("pinfunction"))
                    ):
                        self.dup(
                            e,
                            "PROX-DECAP",
                            "a capacitor against a supply pin of its net is judged there; use a limits entry "
                            f"(rule PROX-DECAP, param max_distance_mm, on pair [{_x}, {y}])",
                        )
                        return
            for cry in as_list(facts.get("crystals")):
                cm = as_map(cry)
                if as_map(cm.get("component")).get("id") != x_id:
                    continue
                clock = {as_map(p).get("id") for p in as_list(cm.get("clock_pins"))}
                load = {as_map(p).get("id") for p in as_list(cm.get("load_caps"))}
                if y_id in clock or y_id in load:
                    self.dup(
                        e,
                        "PROX-CRIT",
                        "a crystal against its clock pin or load capacitor is judged there; use a limits "
                        "entry "
                        "(rule PROX-CRIT, param max_distance_mm or load_cap_max_distance_mm)",
                    )
                    return
        from copperlint.rules.builtin._esd_parts import (
            is_protection,
        )  # the rules package registers every rule

        comps = {str(as_map(c).get("id")): as_map(c) for c in as_list(facts.get("components"))}
        conns = {str(as_map(as_map(c).get("component")).get("id")) for c in as_list(facts.get("connectors"))}
        for x_id, _x, y_id, _y in ends:
            row = static.index.get(x_id)
            info = comps.get(x_id, {})
            if row is None or y_id not in conns:
                continue
            fp = static.footprints[row]
            if is_protection(fp.ref, fp.lib_id, str(info.get("value", "")), str(info.get("role", ""))):
                self.dup(
                    e,
                    "ESD-FIRST",
                    "a protection part against its connector is judged there; use a limits entry "
                    "(rule ESD-FIRST, param max_dist_mm)",
                )
                return

    def _dup_region(self, e: EntryRef) -> None:
        d = e.entry
        pts = as_list(d.get("polygon_mm"))
        if len(pts) < 3:
            return
        shape = _shape(pts)
        comps = {self.n.identity(str(c)) for c in as_list(d.get("components")) if c != "*"}
        if d.get("mode") == "keep_in" and d.get("frame", "board") == "board":
            for part in self.approved("partitions"):
                region = as_list(part.get("region_mm"))
                members = {self.n.identity(str(c)) for c in as_list(part.get("components"))}
                if region and _shape(region) == shape and comps and comps <= members:
                    self.dup(
                        e,
                        "PART-AD",
                        "the parts of an approved partition are kept in its region_mm there; "
                        "list the parts in that partition",
                    )
                    return
        static = self.n.static
        if static is not None and d.get("mode") == "keep_out" and d.get("frame", "board") == "board":
            ox, oy = static.origin
            for area in static.rule_areas:
                if "footprints" not in area.forbids:
                    continue
                ring: Polygon = area.polygon
                have = frozenset((int(x) + ox, int(y) + oy) for x, y in np.asarray(ring.pts).tolist())
                want = frozenset((mm_to_nm(x), mm_to_nm(y)) for x, y in (as_list(p) for p in pts))
                if have == want:
                    self.dup(
                        e,
                        "HARD-KEEPOUT",
                        f"the board's rule area {area.name!r} already keeps parts out of this polygon",
                    )
                    return

    def _dup_orient(self, e: EntryRef) -> None:
        d = e.entry
        comps = [str(c) for c in as_list(d.get("components")) if c != "*"]
        anchored = {
            self.n.identity(str(a.get("component"))): str(a.get("id", "?"))
            for a in self.approved("anchors")
            if "rot_deg" in a
        }
        grouped: dict[str, str] = {}
        for g in self.approved("groups"):
            if "allowed_rot_deg" in g:
                for c in as_list(g.get("components")):
                    grouped.setdefault(self.n.identity(str(c)), str(g.get("id", "?")))
        for c in comps:
            ident = self.n.identity(c)
            if ident in anchored:
                self.dup(
                    e,
                    "HARD-ANCHOR",
                    f"{c} has an approved anchor ({anchored[ident]}) with a rotation; its tolerance is a "
                    f"limits entry (rule HARD-ANCHOR, param rot_tol_mdeg, on part {c})",
                )
                return
            if ident in grouped:
                self.dup(
                    e,
                    "the placer's group constraint",
                    f"{c} is in group {grouped[ident]}, which sets allowed_rot_deg already",
                )
                return

    def _redundant_side(self, e: EntryRef) -> None:
        if e.entry.get("side") != "top":
            return
        board: Mapping[str, Any] = as_map(self.doc.get("board"))
        if board.get("status") not in (None, "approved"):
            board = {}
        if board.get("single_sided_assembly", True) is True:
            self.add(
                "info",
                "primitive-redundant",
                e,
                "",
                "CON-SIDE with side: top on a board that assembles on one side is what SIDE already judges",
            )

    def _redundant_spread(self, e: EntryRef) -> None:
        comps = {self.n.identity(str(c)) for c in as_list(e.entry.get("components"))}
        for g in self.approved("groups"):
            members = {self.n.identity(str(c)) for c in as_list(g.get("components"))}
            if members == comps:
                self.add(
                    "info",
                    "primitive-redundant",
                    e,
                    "",
                    f"these are the parts of group {g.get('id')}, which PROX-GROUP judges against the room "
                    "its parts need; this entry adds an absolute size",
                )
                return

    def _dup_net_len(self, e: EntryRef) -> None:
        d = e.entry
        net = d.get("net")
        if net is None and isinstance(d.get("from"), str) and self.n.static is not None:
            row = self.n.row(_part(d["from"]))
            pin = _pin(d["from"])
            if row is not None and pin is not None:
                fp = self.n.static.footprints[row]
                found = {p.net for p in fp.pads if p.number == pin or p.pinfunction == pin}
                net = next(iter(found)) if len(found) == 1 else None
        if not isinstance(net, str):
            return
        for g in self.approved("matched_groups"):
            members = {part for n in as_list(g.get("nets")) for part in str(n).split("+")}
            if net in members and "max_length_mm" in g:
                self.dup(
                    e,
                    "TIMING-PROXY",
                    f"net {net} is in matched group {g.get('id')} with a max_length_mm; set the length there",
                )
                return
        for dp in self.approved("diff_pairs"):
            if net in (dp.get("p"), dp.get("n")):
                self.dup(
                    e,
                    "DIFF-COUPLE",
                    f"net {net} is in differential pair {dp.get('id')}; its skew and coupling are judged "
                    "there",
                )
                return
