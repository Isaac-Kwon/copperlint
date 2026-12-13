"""Semantic checks of ``layout_patterns`` entries: what the schema cannot express. Pure.

Runs after the schema passed, so shapes and types are known. Codes: ``pattern_width``, ``pattern_lead``,
``pattern_reference``, ``pattern_member_twice``, ``mirror_channels``, ``pattern_lattice``, ``chain_path``,
``pattern_order_from``, ``rail_tie``, ``bank_shape``, ``flow_ref``. Checks that need the board (pads, nets)
are skipped without one; unknown names and pins are reported by the linter's name checks.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, Literal

from copperlint.core.model import BoardStatic
from copperlint.core.units import mm_to_nm
from copperlint.intent.entries import Finding, as_list, as_map

SECTION: Final = "layout_patterns"
TABLE_KINDS: Final = ("array", "mirror")
RAIL_TOL_NM: Final = 1_000
"""Largest difference between the array's lattice step along a tied rail and the rail pitch (1 um)."""


class _Check:
    def __init__(
        self,
        doc: Mapping[str, Any],
        static: BoardStatic | None,
        identity: Callable[[str], str],
        row_of: Callable[[str], int | None],
    ) -> None:
        self.doc, self.static, self.identity, self.row_of = doc, static, identity, row_of
        self.entries = [as_map(e) for e in as_list(doc.get(SECTION))]
        self.by_id: dict[str, Mapping[str, Any]] = {}
        for e in self.entries:
            self.by_id.setdefault(str(e.get("id")), e)
        self.out: list[Finding] = []
        self.path = ""
        self.ref = ""

    def add(self, code: str, loc: str, message: str, severity: Literal["error", "warning"] = "error") -> None:
        where = f"{self.path}.{loc}" if loc else self.path
        self.out.append(Finding(severity, code, where, message, self.ref))

    def run(self) -> list[Finding]:
        for i, e in enumerate(self.entries):
            self.path, self.ref = f"{SECTION}[{i}]", f"{SECTION}/{e.get('id')}"
            kind = e.get("kind")
            self.duplicates(e)
            if kind in TABLE_KINDS:
                self.table(e)
            if kind == "mirror" and len(as_list(e.get("channels"))) != 2:
                self.add("mirror_channels", "channels", "a mirror has exactly 2 channels")
            if kind == "array":
                self.lattice(e, len(as_list(e.get("channels"))))
                self.order_from(e)
            elif kind == "chain":
                self.chain(e)
            elif kind == "edge_rail":
                self.rail_tie(e)
            elif kind == "bank":
                self.bank(e)
            elif kind == "flow":
                self.flow(e)
        self.shared_members()
        return self.out

    # ---- members
    def members(self, e: Mapping[str, Any]) -> list[tuple[str, str]]:
        """``(location, token)`` of every part the entry lists as a member (chain links are a path)."""
        out: list[tuple[str, str]] = []
        for k, ch in enumerate(as_list(e.get("channels"))):
            for j, t in enumerate(as_list(as_map(ch).get("parts"))):
                if isinstance(t, str):
                    out.append((f"channels[{k}].parts[{j}]", t))
        for k, stage in enumerate(as_list(e.get("stages"))):
            out += [(f"stages[{k}][{j}]", str(t)) for j, t in enumerate(as_list(stage))]
        out += [(f"parts[{j}]", str(t)) for j, t in enumerate(as_list(e.get("parts")))]
        for k, block in enumerate(as_list(e.get("blocks"))):
            out += [
                (f"blocks[{k}].parts[{j}]", str(t)) for j, t in enumerate(as_list(as_map(block).get("parts")))
            ]
        if e.get("kind") == "bank":
            out.insert(0, ("source", str(e.get("source"))))
        return out

    def duplicates(self, e: Mapping[str, Any]) -> None:
        seen: set[str] = set()
        for loc, tok in self.members(e):
            ident = self.identity(tok)
            if ident in seen:
                self.add("pattern_member_twice", loc, f"{tok} is listed twice in this entry")
            seen.add(ident)

    def shared_members(self) -> None:
        owner: dict[str, str] = {}
        for i, e in enumerate(self.entries):
            if e.get("kind") not in TABLE_KINDS or e.get("status") != "approved":
                continue
            self.path, self.ref = f"{SECTION}[{i}]", f"{SECTION}/{e.get('id')}"
            for loc, tok in self.members(e):
                first = owner.setdefault(self.identity(tok), self.ref)
                if first != self.ref:
                    self.add("pattern_member_twice", loc, f"{tok} is also in {first}", "warning")

    # ---- array and mirror
    def table(self, e: Mapping[str, Any]) -> None:
        channels = [as_list(as_map(c).get("parts")) for c in as_list(e.get("channels"))]
        if not channels:
            return
        width = len(channels[0])
        for k, parts in enumerate(channels):
            if len(parts) != width:
                self.add(
                    "pattern_width", f"channels[{k}].parts", f"{len(parts)} parts, channel 0 has {width}"
                )
        roles = e.get("roles")
        if roles is not None and len(as_list(roles)) != width:
            self.add("pattern_width", "roles", f"{len(as_list(roles))} roles for {width} columns")
        lead = int(e.get("lead", 0))
        for k, parts in enumerate(channels):
            if lead >= len(parts) or parts[lead] is None:
                self.add("pattern_lead", "lead", f"channel {k} has no part in column {lead}")
                break
        ref = int(e.get("reference", 0))
        if ref >= len(channels):
            self.add(
                "pattern_reference", "reference", f"channel {ref} does not exist ({len(channels)} channels)"
            )

    def lattice(self, e: Mapping[str, Any], n: int) -> None:
        raw = e.get("lattice")
        if raw is None:
            return
        lat = as_map(raw)
        ax, ay = (mm_to_nm(v) for v in lat["pitch_mm"])
        if ax == 0 and ay == 0:
            self.add("pattern_lattice", "lattice.pitch_mm", "the pitch vector is zero")
        per_row = int(lat.get("per_row", n))
        if per_row < 1:
            self.add("pattern_lattice", "lattice.per_row", "per_row must be at least 1")
        row = lat.get("row_pitch_mm")
        if row is None:
            if 1 <= per_row < n:
                self.add("pattern_lattice", "lattice", "row_pitch_mm is required when per_row < channels")
            return
        bx, by = (mm_to_nm(v) for v in row)
        if ax * by - ay * bx == 0 and (ax or ay):
            self.add(
                "pattern_lattice", "lattice.row_pitch_mm", "the row pitch is zero or parallel to the pitch"
            )

    def leads(self, e: Mapping[str, Any]) -> list[str] | None:
        lead = int(e.get("lead", 0))
        out: list[str] = []
        for ch in as_list(e.get("channels")):
            parts = as_list(as_map(ch).get("parts"))
            if lead >= len(parts) or parts[lead] is None:
                return None
            out.append(self.identity(str(parts[lead])))
        return out

    # ---- chain
    def sequence(self, e: Mapping[str, Any]) -> list[str] | None:
        """The chained parts in link order, or ``None`` when the links are not a simple path."""
        seq: list[str] = []
        for link in as_list(e.get("links")):
            a = self.identity(str(as_map(link).get("from")).partition(".")[0])
            b = self.identity(str(as_map(link).get("to")).partition(".")[0])
            if not seq:
                seq = [a]
            if seq[-1] != a or b in seq:
                return None
            seq.append(b)
        return seq

    def chain(self, e: Mapping[str, Any]) -> None:
        seq = self.sequence(e)
        if seq is None:
            self.add(
                "chain_path", "links", "the links are not a simple path: each must start where the last ends"
            )
            return
        self.lattice(e, len(seq))
        aid = e.get("array")
        if aid is None:
            return
        array = self.by_id.get(str(aid))
        if array is None or array.get("kind") != "array":
            self.add("chain_path", "array", f"no array entry {aid}")
            return
        leads = self.leads(array)
        if leads is not None and leads != seq:
            self.add("chain_path", "links", f"the chained parts are not the channel leads of {aid} in order")

    # ---- order_from
    def order_from(self, e: Mapping[str, Any]) -> None:
        source = as_map(e.get("order_from"))
        for key, kind in (("chain", "chain"), ("rail", "edge_rail")):
            if key not in source:
                continue
            other = self.by_id.get(str(source[key]))
            loc = f"order_from.{key}"
            if other is None or other.get("kind") != kind:
                self.add("pattern_order_from", loc, f"no {kind} entry {source[key]}")
                return
            channels = [
                [self.identity(str(t)) for t in as_list(as_map(c).get("parts")) if t is not None]
                for c in as_list(e.get("channels"))
            ]
            order = self.chain_order(other, channels) if key == "chain" else self.rail_order(e, other)
            if order is not None and any(b <= a for a, b in zip(order, order[1:], strict=False)):
                self.add(
                    "pattern_order_from", loc, f"the channel order differs from the order of {source[key]}"
                )

    def chain_order(self, chain: Mapping[str, Any], channels: Sequence[Sequence[str]]) -> list[int] | None:
        """Chain position of every channel in channel order (-1 for a channel outside the chain)."""
        seq = self.sequence(chain)
        if seq is None:
            return None
        at = {ident: i for i, ident in enumerate(seq)}
        return [min((at[m] for m in ch if m in at), default=-1) for ch in channels]

    def rail_order(self, array: Mapping[str, Any], rail: Mapping[str, Any]) -> list[int] | None:
        """The channel each rail part serves, in rail order: the one channel it is in or shares a net with,
        counting only nets that reach a single channel. Parts serving no one channel are left out."""
        if self.static is None:
            return None
        fps = self.static.footprints
        net_channels: dict[str, set[int]] = {}
        row_channel: dict[int, int] = {}
        for k, ch in enumerate(as_list(array.get("channels"))):
            for t in as_list(as_map(ch).get("parts")):
                row = None if t is None else self.row_of(str(t))
                if row is None:
                    continue
                row_channel[row] = k
                for pad in fps[row].pads:
                    if pad.net is not None:
                        net_channels.setdefault(pad.net, set()).add(k)
        out: list[int] = []
        for t in as_list(rail.get("parts")):
            row = self.row_of(str(t))
            if row is None:
                continue
            found = {row_channel[row]} if row in row_channel else set[int]()
            if not found:
                for pad in fps[row].pads:
                    served = net_channels.get(pad.net or "", set[int]())
                    if len(served) == 1:
                        found |= served
            if len(found) == 1:
                out.append(found.pop())
        return out

    # ---- rail, bank, flow
    def rail_tie(self, e: Mapping[str, Any]) -> None:
        aid = e.get("array")
        if aid is None:
            return
        array = self.by_id.get(str(aid))
        if array is None or array.get("kind") != "array":
            self.add("rail_tie", "array", f"no array entry {aid}")
            return
        raw = array.get("lattice")
        if raw is None:
            return
        lat = as_map(raw)
        per_row = int(lat.get("per_row", len(as_list(array.get("channels")))))
        step = lat["row_pitch_mm"] if per_row == 1 and "row_pitch_mm" in lat else lat["pitch_mm"]
        along = 0 if e.get("edge") in ("N", "S") else 1
        if abs(abs(mm_to_nm(step[along])) - mm_to_nm(e["pitch_mm"])) > RAIL_TOL_NM:
            self.add("rail_tie", "pitch_mm", f"differs from the lattice step of {aid} along the edge")

    def bank(self, e: Mapping[str, Any]) -> None:
        pins = [str(p) for p in as_list(e.get("source_pins"))]
        parts = [str(t) for t in as_list(e.get("parts"))]
        if len(pins) != len(parts):
            self.add("bank_shape", "source_pins", f"{len(pins)} source pins for {len(parts)} parts")
        source = str(e.get("source"))
        row = self.row_of(source)
        for k, token in enumerate(pins):
            comp, _, pin = token.partition(".")
            if self.identity(comp) != self.identity(source):
                self.add("bank_shape", f"source_pins[{k}]", f"{token} is not a pin of {source}")
            elif self.static is not None and row is not None:
                if not any(pin in (p.number, p.pinfunction) for p in self.static.footprints[row].pads):
                    self.add("bank_shape", f"source_pins[{k}]", f"{source} has no pin {pin}")
        if self.static is None:
            return
        for k, t in enumerate(parts):
            r = self.row_of(t)
            if r is not None and len(self.static.footprints[r].pads) != 2:
                self.add("bank_shape", f"parts[{k}]", f"{t} does not have 2 pads")

    def flow(self, e: Mapping[str, Any]) -> None:
        cid = e.get("analog_channel")
        if cid is None:
            return
        for c in as_list(self.doc.get("analog_channels")):
            if as_map(c).get("id") == cid and as_map(c).get("status") == "approved":
                return
        severity: Literal["error", "warning"] = "error" if e.get("status") == "approved" else "warning"
        self.add("flow_ref", "analog_channel", f"no approved analog_channels entry {cid}", severity)


def pattern_findings(
    doc: Mapping[str, Any],
    static: BoardStatic | None,
    identity: Callable[[str], str],
    row_of: Callable[[str], int | None],
) -> list[Finding]:
    """Findings of every ``layout_patterns`` entry, in entry order. ``identity`` names a component token's
    part (two tokens of one part give one value); ``row_of`` is its footprint row, ``None`` without a
    board."""
    return _Check(doc, static, identity, row_of).run()
