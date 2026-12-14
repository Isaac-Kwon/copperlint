"""Propose ``layout_patterns`` entries from the netlist and the sheet hierarchy. Pure and deterministic.

Placement is never read: a position is not evidence. Methods, in order:

1. **Sheets**: instances of one sheet (equal symbols) are an array, members aligned by symbol
   (``mirror.counterparts``), channels in natural order of the sheet names.
2. **Isomorphism** (parts no sheet covers): master trees of the netlist graph with equal signatures (1-WL
   colour refinement inside the tree). Three or more are an array, exactly two a mirror. Capacitors and other
   parts on power rails only are interchangeable in a netlist: they are given out by reference order, and only
   when the board holds exactly one per channel.
3. **Reference offsets** break ties in the alignment.
4. **Chains**: output to input pin pairs (``data/chain_pins.yaml``) on two-part nets between like parts.
5. **Filter channels** (parts no table above covers): a two-pad series part between a connector or IC on one
   side and an IC on the other, with like shunt parts to a rail on its two nets. Three or more alike (same
   parts, same shunts, same two masters) are an array, in the order of the IC's pins.
6. **Banks**: three or more like two-pad parts from one IC's pins to one other part each.
7. **Edge rails**: like connectors, one per array channel; proposed only when an approved anchor or rail names
   the edge, else listed.
8. **Lattice**: only from a rail whose pitch approved intent gives.

Every entry is ``status: proposed``. All thresholds are heuristics.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any, Final

import yaml

from copperlint.core.model import BoardStatic, Pad
from copperlint.intent.assembly import graph as gr
from copperlint.intent.assembly.mirror import counterparts
from copperlint.intent.assembly.params import Params
from copperlint.intent.entries import as_list, as_map
from copperlint.intent.facts import extract_facts
from copperlint.rules.tokens import resolve

DETECTOR_VERSION: Final = 1
SOURCE: Final = f"patterns-detect@{DETECTOR_VERSION}"
ROUNDS: Final = 10
"""Most colour refinement rounds."""
BANK_MIN: Final = 3
MAX_CHANNELS: Final = 64
MAX_CHANNEL_PARTS: Final = 200
MAX_ROW_PARTS: Final = 128
MAX_LINKS: Final = 256
PITCH_STEP_NM: Final = 500_000
"""(heuristic) A pitch guessed from the connector body is rounded up to this step."""

_PIN_OK: Final = re.compile(r"^[A-Za-z0-9_+-]+$")
_ID_BAD: Final = re.compile(r"[^A-Za-z0-9_.-]+")
_REF_NUM: Final = re.compile(r"(\d+)$")

Entry = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Detection:
    entries: tuple[Entry, ...]
    """Proposed ``layout_patterns`` entries: arrays and mirrors, chains, banks, edge rails."""
    listed: tuple[str, ...]
    """Patterns seen but not proposed, and why."""


@dataclass
class _Table:
    """An array or mirror being built: ``channels[k][j]`` is the row of member ``j`` in channel ``k``."""

    kind: str
    ids: list[str]
    channels: list[list[int]]
    evidence: str
    notes: list[str]
    entry_id: str = ""
    order_from: str = ""
    lattice: Entry | None = None


@cache
def chain_pairs() -> tuple[tuple[str, str], ...]:
    text = resources.files("copperlint.intent").joinpath("data", "chain_pins.yaml").read_text("utf-8")
    return tuple((str(a).upper(), str(b).upper()) for a, b in yaml.safe_load(text)["pairs"])


def _digest(value: object) -> str:
    return hashlib.sha256(repr(value).encode("utf-8", "replace")).hexdigest()


class _Detector:
    def __init__(self, static: BoardStatic, intent: Mapping[str, Any]) -> None:
        self.static, self.intent = static, intent
        self.fps = static.footprints
        self.graph = gr.build_graph(static, extract_facts(static, None, None, {}), {}, Params())
        self.rails = {r.net: r.kind for r in self.graph.rails}
        self.on_net: dict[str, set[int]] = {}
        for r, fp in enumerate(self.fps):
            for p in fp.pads:
                if p.net is not None:
                    self.on_net.setdefault(p.net, set()).add(r)
        self.colour = [_digest((fp.lib_id, fp.field("Value") or "", len(fp.pads))) for fp in self.fps]
        self.listed: list[str] = []
        self.used_ids: set[str] = set()

    # ---- small helpers
    def order(self, row: int) -> tuple[Any, str]:
        return gr.natural(self.fps[row].ref), self.fps[row].key

    def new_id(self, prefix: str, name: str) -> str:
        base = f"{prefix}_{_ID_BAD.sub('_', name).strip('_.-') or 'x'}"[:56]
        out, i = base, 2
        while out in self.used_ids:
            out, i = f"{base}_{i}", i + 1
        self.used_ids.add(out)
        return out

    def rail_only(self, row: int) -> bool:
        nets = [p.net for p in self.fps[row].pads if p.net is not None]
        return bool(nets) and all(n in self.rails for n in nets)

    def pin(self, row: int, pad: Pad) -> str:
        """A pin token: the pin name when it names this pad alone, else the pad number."""
        name = pad.pinfunction or ""
        fp = self.fps[row]
        numbers = {p.number for p in fp.pads if name in (p.pinfunction, p.number)}
        return f"{fp.key}.{name if _PIN_OK.match(name) and numbers == {pad.number} else pad.number}"

    def columns(self, rows: Sequence[int], chained: set[int]) -> list[int]:
        """Column order of a channel: the lead (a chained part, else an IC, else most pads) first."""

        def lead(r: int) -> tuple[Any, ...]:
            ic = self.graph.nodes[r].role == "ic"
            return (r not in chained, not ic, -len(self.fps[r].pads), self.order(r))

        first = min(rows, key=lead)
        return [first, *sorted((r for r in rows if r != first), key=self.order)]

    # ---- 1. sheets
    def sheet_tables(self, chained: set[int]) -> list[_Table]:
        under: dict[tuple[str, ...], list[tuple[tuple[tuple[str, ...], str], int]]] = {}
        for r, fp in enumerate(self.fps):
            if fp.symbol_path is None:
                continue
            parts = fp.symbol_path.split("/")[1:]
            for depth in range(1, len(parts)):
                under.setdefault(tuple(parts[:depth]), []).append(((tuple(parts[depth:-1]), parts[-1]), r))
        alike: dict[tuple[int, tuple[Any, ...]], list[tuple[str, ...]]] = {}
        for segs, rows in under.items():
            if len(rows) >= 2:
                alike.setdefault((len(segs), tuple(sorted(k for k, _ in rows))), []).append(segs)
        claimed: set[int] = set()
        out: list[_Table] = []
        for key in sorted(alike):  # the highest level first
            found = [s for s in alike[key] if not claimed & {r for _, r in under[s]}]
            if len(found) < 2:
                continue
            named = [(self.sheet_label(s, [r for _, r in under[s]]), s) for s in found]
            named.sort(key=lambda t: (gr.natural(t[0]), t[1]))
            first = self.columns([r for _, r in under[named[0][1]]], chained)
            if len(named) > MAX_CHANNELS or len(first) > MAX_CHANNEL_PARTS:
                self.listed.append(f"sheet array of {len(named)} x {len(first)} parts is over the size caps")
                continue
            channels = [first]
            for _, segs in named[1:]:
                pairs = counterparts(self.static, first, by="sheet", sheet="/" + "/".join(segs)).pairs
                if len(pairs) == len(first):
                    channels.append([pairs[r] for r in first])
            if len(channels) != len(named):
                self.listed.append(f"sheet instances like {named[0][0]}: members do not match one to one")
                continue
            claimed.update(r for ch in channels for r in ch)
            names = [n for n, _ in named]
            ids = [n.rsplit("/", 1)[-1] for n in names]
            if len(set(ids)) != len(ids) or any(_ID_BAD.search(i) or not 0 < len(i) <= 32 for i in ids):
                ids = [f"CH{k + 1}" for k in range(len(names))]
            evidence = f"{len(names)} instances of one sheet ({names[0]} .. {names[-1]})"
            out.append(_Table("array", ids, channels, evidence, []))
        return out

    def sheet_label(self, segs: tuple[str, ...], rows: Sequence[int]) -> str:
        for r in sorted(rows, key=self.order):
            comps = [c for c in (self.fps[r].field("Sheetname") or "").split("/") if c]
            if len(comps) >= len(segs):
                return "/".join(comps[: len(segs)])
        return "/".join(s[:8] for s in segs)

    # ---- 2. isomorphism
    def label(self, row: int, pad: Pad) -> str:
        """What tells a pin from another: nothing for an unnamed two-pad part (it may be turned)."""
        if pad.pinfunction:
            return pad.pinfunction
        return "" if len(self.fps[row].pads) == 2 else pad.number

    def refine(self, rows: Sequence[int]) -> dict[int, str]:
        """Colours of the parts of one master tree, from the tree's own connections."""
        inside = set(rows)
        links: dict[int, list[tuple[str, str, int]]] = {r: [] for r in rows}
        outer: dict[int, list[tuple[str, str]]] = {r: [] for r in rows}
        for r in rows:
            for p in self.fps[r].pads:
                if p.net is None:
                    continue
                mine = self.label(r, p)
                if p.net in self.rails:
                    outer[r].append((mine, self.rails[p.net]))
                    continue
                others = self.on_net[p.net]
                near = [] if len(others) > gr.FANOUT_MAX else sorted(others & inside - {r})
                for q in near:
                    for other in self.fps[q].pads:
                        if other.net == p.net:
                            links[r].append((mine, self.label(q, other), q))
                if not near or others - inside:
                    outer[r].append((mine, "out"))
        colour = {r: _digest((self.colour[r], sorted(outer[r]))) for r in rows}
        for _ in range(min(ROUNDS, len(rows))):
            colour = {
                r: _digest((colour[r], sorted((a, b, colour[q]) for a, b, q in links[r]))) for r in rows
            }
        return colour

    def iso_tables(self, claimed: set[int], chained: set[int]) -> list[_Table]:
        groups: dict[tuple[str, ...], list[tuple[list[int], dict[int, str], list[int]]]] = {}
        for m in self.graph.masters:
            tree = [m, *self.graph.dependents(m)]
            if claimed & set(tree):
                continue
            core = [r for r in tree if r == m or not self.rail_only(r)]
            if len(core) < 2:
                continue
            colour = self.refine(core)
            extra = [r for r in tree if r not in colour]
            groups.setdefault(tuple(sorted(colour.values())), []).append((core, colour, extra))
        found: list[tuple[list[list[int]], set[str]]] = []
        for trees in sorted(groups.values(), key=lambda ts: min(self.order(t[0][0]) for t in ts)):
            if len(trees) < 2:
                continue
            trees.sort(key=lambda t: self.order(self.columns(t[0], chained)[0]))
            core, colour, _ = trees[0]
            first = self.columns(core, chained)
            if len(trees) > MAX_CHANNELS or len(first) > MAX_CHANNEL_PARTS:
                self.listed.append(f"{len(trees)} like blocks of {len(first)} parts are over the size caps")
                continue
            channels = [first]
            for other, other_colour, _extra in trees[1:]:
                channels.append(self.align(first, colour, other, other_colour))
            wanted = {self.rail_colour(r) for _, _, extra in trees for r in extra}
            found.append((channels, wanted))
        self.share_rail_parts(found, claimed)
        out: list[_Table] = []
        for channels, _ in found:
            n = len(channels)
            leads = ", ".join(self.fps[c[0]].ref for c in channels[:8])
            table = _Table(
                "mirror" if n == 2 else "array",
                [f"CH{k + 1}" for k in range(n)],
                channels,
                f"{n} netlist-identical blocks around {leads}",
                [],
            )
            if n == 2:
                table.notes.append(
                    "assume: the pair is mirrored about a vertical axis; the netlist cannot say"
                )
            out.append(table)
        return out

    def align(
        self,
        first: Sequence[int],
        colour: Mapping[int, str],
        other: Sequence[int],
        other_colour: Mapping[int, str],
    ) -> list[int]:
        """``other``'s parts in the column order of ``first``: by colour, then the reference offset of the
        leads, then reference order."""
        ordered = sorted(other, key=self.order)
        lead = next(r for r in ordered if other_colour[r] == colour[first[0]])
        offset = self.offset(first[0], lead)
        hint = counterparts(self.static, first, by="offset", offset=offset).pairs if offset else {}
        free: dict[str, list[int]] = {}
        for r in ordered:
            free.setdefault(other_colour[r], []).append(r)
        out: list[int] = []
        for r in first:
            pool = free[colour[r]]
            pick = hint.get(r)
            row = pick if pick is not None and pick in pool else pool[0]
            pool.remove(row)
            out.append(row)
        return out

    def offset(self, a: int, b: int) -> int:
        x, y = _REF_NUM.search(self.fps[a].ref), _REF_NUM.search(self.fps[b].ref)
        return int(y.group(1)) - int(x.group(1)) if x and y else 0

    def rail_colour(self, row: int) -> str:
        """Like rail-only parts: the same part on the same rails."""
        return _digest((self.colour[row], sorted({p.net or "" for p in self.fps[row].pads})))

    def share_rail_parts(self, found: list[tuple[list[list[int]], set[str]]], claimed: set[int]) -> None:
        """Give the parts that sit on rails only to the channels: one like part per channel, or none."""
        pool: dict[str, list[int]] = {}
        for r in range(len(self.fps)):
            if r not in claimed and self.rail_only(r):
                pool.setdefault(self.rail_colour(r), []).append(r)
        for rows in sorted(pool.values(), key=lambda v: self.order(v[0])):
            key = self.rail_colour(rows[0])
            takers = [channels for channels, wanted in found if key in wanted]
            if not takers:
                continue
            rows.sort(key=self.order)
            takers = [channels for channels in takers if len(channels) == len(rows)]
            if len(takers) != 1:
                refs = ", ".join(self.fps[r].ref for r in rows[:8])
                self.listed.append(f"rail-only parts {refs}: the netlist does not say which channel")
                continue
            for channel, r in zip(takers[0], rows, strict=True):
                channel.append(r)

    # ---- 3b. filter channels
    def shunts_and_ends(self, net: str, series: int, claimed: set[int]) -> tuple[list[int], list[int]]:
        """``(shunts, ends)`` on ``net`` beside ``series``: the free two-pad parts to a rail, and the rest."""
        shunts: list[int] = []
        ends: list[int] = []
        for r in sorted(self.on_net[net] - {series}, key=self.order):
            pads = self.fps[r].pads
            other = [p.net for p in pads if p.net != net]
            shunt = len(pads) == 2 and len(other) == 1 and other[0] in self.rails and r not in claimed
            (shunts if shunt else ends).append(r)
        return shunts, ends

    def filter_tables(self, claimed: set[int]) -> list[_Table]:
        found: dict[tuple[Any, ...], list[tuple[tuple[Any, int], list[int]]]] = {}
        for s, fp in enumerate(self.fps):
            nets = [p.net for p in fp.pads if p.net is not None and p.net not in self.rails]
            if s in claimed or len(fp.pads) != 2 or len(set(nets)) != 2:
                continue
            sides: list[tuple[int, str, list[int]]] = []
            for net in nets:
                shunts, ends = self.shunts_and_ends(net, s, claimed)
                if len(ends) == 1 and self.graph.nodes[ends[0]].role in ("ic", "connector"):
                    sides.append((ends[0], net, shunts))
            if len(sides) != 2 or not (sides[0][2] or sides[1][2]):
                continue
            # the IC side first, so every channel is described the same way round
            sides.sort(key=lambda t: (self.graph.nodes[t[0]].role != "ic", self.order(t[0])))
            (a, net_a, shunts_a), (b, _, shunts_b) = sides
            if self.graph.nodes[a].role != "ic" or a == b:
                continue
            members = [
                (
                    side,
                    self.colour[r],
                    self.rails[next(p.net for p in self.fps[r].pads if p.net in self.rails)],
                    r,
                )
                for side, shunts in enumerate((shunts_a, shunts_b))
                for r in shunts
            ]
            members.sort(key=lambda t: (t[0], t[1], t[2], self.order(t[3])))
            shape = (self.colour[s], a, b, tuple(t[:3] for t in members))
            pin = min((p.number for p in self.fps[a].pads if p.net == net_a), key=gr.natural)
            found.setdefault(shape, []).append(((gr.natural(pin), s), [s, *(t[3] for t in members)]))
        out: list[_Table] = []
        taken: set[int] = set()
        for shape, group in sorted(found.items(), key=lambda kv: min(self.order(c[0]) for _, c in kv[1])):
            channels = [c for _, c in sorted(group)]
            rows = [r for c in channels for r in c]
            if not 3 <= len(channels) <= MAX_CHANNELS or len(set(rows)) != len(rows) or taken & set(rows):
                continue
            taken.update(rows)
            leads = ", ".join(self.fps[c[0]].ref for c in channels[:8])
            evidence = (
                f"{len(channels)} like filter channels into {self.fps[int(shape[1])].ref} around {leads}"
            )
            out.append(_Table("array", [f"CH{k + 1}" for k in range(len(channels))], channels, evidence, []))
        return out

    # ---- 4. chains
    def pin_keys(self, pad: Pad) -> list[tuple[int, int, str]]:
        """``(pair, side, number)`` of every chain pin name the pad's function holds."""
        text = (pad.pinfunction or "").replace("~{", "").replace("}", "").upper()
        out: list[tuple[int, int, str]] = []
        for alt in re.sub(r"_\d+$", "", text).split("/"):
            for i, pair in enumerate(chain_pairs()):
                for side, name in enumerate(pair):
                    m = re.fullmatch(re.escape(name) + r"(\d*)", alt)
                    if m:
                        out.append((i, side, m.group(1)))
        return out

    def chains(self) -> list[list[tuple[int, Pad, int, Pad]]]:
        """Simple paths of ``(from row, from pad, to row, to pad)`` links."""
        links: dict[tuple[int, int], tuple[Pad, Pad]] = {}
        for net in sorted(self.on_net):
            rows = sorted(self.on_net[net])
            if net in self.rails or len(rows) != 2 or self.colour[rows[0]] != self.colour[rows[1]]:
                continue
            for a, b in ((rows[0], rows[1]), (rows[1], rows[0])):
                for out in (p for p in self.fps[a].pads if p.net == net):
                    want = {(i, n) for i, side, n in self.pin_keys(out) if side == 0}
                    for into in (p for p in self.fps[b].pads if p.net == net):
                        if want & {(i, n) for i, side, n in self.pin_keys(into) if side == 1}:
                            links.setdefault((a, b), (out, into))
        succ: dict[int, list[int]] = {}
        pred: dict[int, list[int]] = {}
        for a, b in sorted(links):
            succ.setdefault(a, []).append(b)
            pred.setdefault(b, []).append(a)
        step = {a: bs[0] for a, bs in succ.items() if len(bs) == 1 and len(pred[bs[0]]) == 1}
        ends = set(step.values())
        paths: list[list[tuple[int, Pad, int, Pad]]] = []
        for start in sorted((a for a in step if a not in ends), key=self.order):
            path: list[tuple[int, Pad, int, Pad]] = []
            a = start
            while a in step and len(path) < MAX_LINKS:
                b = step[a]
                path.append((a, links[a, b][0], b, links[a, b][1]))
                a = b
            paths.append(path)
        return paths

    # ---- 5. banks
    def banks(self) -> list[Entry]:
        found: dict[tuple[int, str], list[tuple[int, Pad]]] = {}
        for r, fp in enumerate(self.fps):
            nets = [p.net for p in fp.pads if p.net is not None and p.net not in self.rails]
            if len(fp.pads) != 2 or len(set(nets)) != 2:
                continue
            sides = [(n, self.on_net[n] - {r}) for n in nets]
            if any(len(others) != 1 for _, others in sides):
                continue
            sources = [(min(o), n) for n, o in sides if self.graph.nodes[min(o)].role == "ic"]
            if not sources:
                continue
            ic, net = min(sources, key=lambda t: self.order(t[0]))
            pads = [p for p in self.fps[ic].pads if p.net == net]
            pad = min(pads, key=lambda p: gr.natural(p.number))
            found.setdefault((ic, self.colour[r]), []).append((r, pad))
        out: list[Entry] = []
        for (ic, _), group in sorted(found.items(), key=lambda kv: self.order(kv[1][0][0])):
            members = sorted(group, key=lambda t: (gr.natural(t[1].number), self.order(t[0])))
            distinct = len({p.number for _, p in members}) == len(members)
            if not BANK_MIN <= len(members) <= MAX_ROW_PARTS or not distinct:
                continue
            refs = [self.fps[r].ref for r, _ in members]
            source = self.fps[ic]
            out.append(
                self.entry(
                    self.new_id("pat_bank", f"{source.ref}_{refs[0]}"),
                    "bank",
                    f"{len(refs)} like two-pad parts on pins of {source.ref}: {', '.join(refs[:8])}",
                    source=source.key,
                    source_pins=[self.pin(ic, p) for _, p in members],
                    parts=[self.fps[r].key for r, _ in members],
                )
            )
        return out

    # ---- 6, 7. edge rails and the lattice
    def approved(self, section: str) -> list[Mapping[str, Any]]:
        return [e for e in map(as_map, as_list(self.intent.get(section))) if e.get("status") == "approved"]

    def row_of(self, token: object) -> int | None:
        return resolve(self.static, self.intent, token).row if isinstance(token, str) else None

    def rails_of(self, table: _Table) -> list[Entry]:
        channel_of = {r: k for k, ch in enumerate(table.channels) for r in ch}
        by_lib: dict[str, dict[int, list[int]]] = {}
        for r, fp in enumerate(self.fps):
            if self.graph.nodes[r].role != "connector":
                continue
            served = {channel_of[r]} if r in channel_of else set[int]()
            if not served:
                for p in fp.pads:
                    if p.net is None or p.net in self.rails:
                        continue
                    near = {channel_of[q] for q in self.on_net[p.net] if q in channel_of}
                    if len(near) == 1:
                        served |= near
            if len(served) == 1:
                by_lib.setdefault(fp.lib_id, {}).setdefault(served.pop(), []).append(r)
        out: list[Entry] = []
        for _, per in sorted(by_lib.items()):
            if not 2 <= len(per) <= MAX_ROW_PARTS or any(len(v) != 1 for v in per.values()):
                continue
            rows = [per[k][0] for k in sorted(per)]
            refs = ", ".join(self.fps[r].ref for r in rows)
            edge, pitch = self.rail_facts(rows)
            if edge is None:
                why = "no approved anchor names the edge"
                self.listed.append(f"edge rail {refs} (one per channel of {table.entry_id}): {why}")
                continue
            note = ""
            if pitch is None:
                pitch = -(-self.body(rows[0]) // PITCH_STEP_NM) * PITCH_STEP_NM
                note = "assume: pitch from the connector body size; set the real pitch"
            elif len(rows) == len(table.channels) and table.kind == "array" and table.lattice is None:
                step = [0, pitch / 1e6] if edge in ("W", "E") else [pitch / 1e6, 0]
                table.lattice = {"pitch_mm": step, "per_row": len(table.channels)}
            fields: Entry = {"parts": [self.fps[r].key for r in rows], "edge": edge, "pitch_mm": pitch / 1e6}
            if table.kind == "array":
                fields["array"] = table.entry_id
            entry = self.entry(
                self.new_id("pat_rail", self.fps[rows[0]].ref),
                "edge_rail",
                f"connectors {refs}, one per channel of {table.entry_id}",
                **fields,
            )
            if note:
                entry["note"] = note
            out.append(entry)
        return out

    def rail_facts(self, rows: Sequence[int]) -> tuple[str | None, int | None]:
        """Edge and pitch (nm) of a rail as approved intent gives them: a rail entry over these parts, else
        anchors of them (an edge; a pitch when two have positions along it)."""
        for e in self.approved("layout_patterns"):
            if e.get("kind") == "edge_rail":
                if set(rows) & {self.row_of(t) for t in as_list(e.get("parts"))}:
                    return str(e.get("edge")), round(float(e["pitch_mm"]) * 1e6)
        edges: set[str] = set()
        spots: list[tuple[int, Any]] = []
        for a in self.approved("anchors"):
            row = self.row_of(a.get("component"))
            if row is None or row not in rows:
                continue
            if a.get("edge"):
                edges.add(str(a["edge"]))
            if a.get("at_mm"):
                spots.append((rows.index(row), a["at_mm"]))
        if len(edges) != 1:
            return None, None
        edge = edges.pop()
        along = 1 if edge in ("W", "E") else 0
        spots.sort()
        if len(spots) < 2 or spots[0][0] == spots[-1][0]:
            return edge, None
        span = round(abs(float(spots[-1][1][along]) - float(spots[0][1][along])) * 1e6)
        return edge, span // (spots[-1][0] - spots[0][0]) or None

    def body(self, row: int) -> int:
        """Longest side (nm) of the part's courtyard, else of the box of its pad centres."""
        fp = self.fps[row]
        points = [(int(x), int(y)) for poly in fp.courtyard_mount for x, y in poly.pts]
        points = points or [p.at for p in fp.pads]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return max(max(xs) - min(xs), max(ys) - min(ys), PITCH_STEP_NM)

    # ---- entries
    def entry(self, entry_id: str, kind: str, evidence: str, **fields: Any) -> Entry:
        return {
            "id": entry_id,
            "kind": kind,
            "status": "proposed",
            "provenance": {"by": "auto", "source": SOURCE, "evidence": evidence[:500]},
            **fields,
        }

    def table_entry(self, t: _Table) -> Entry:
        channels = [
            {"id": i, "parts": [self.fps[r].key for r in ch]} for i, ch in zip(t.ids, t.channels, strict=True)
        ]
        fields: Entry = {"channels": channels}
        if t.kind == "mirror":
            fields["relation"] = "mirror_x"
        if t.lattice is not None:
            fields["lattice"] = t.lattice
        if t.order_from:
            fields["order_from"] = {"chain": t.order_from}
        entry = self.entry(t.entry_id, t.kind, t.evidence, **fields)
        if t.notes:
            entry["note"] = "; ".join(t.notes)
        return entry

    def run(self) -> Detection:
        paths = self.chains()
        chained = {r for path in paths for link in path for r in (link[0], link[2])}
        tables = self.sheet_tables(chained)
        claimed = {r for t in tables for ch in t.channels for r in ch}
        tables += self.iso_tables(claimed, chained)
        claimed = {r for t in tables for ch in t.channels for r in ch}
        tables += self.filter_tables(claimed | chained)
        for t in tables:
            t.entry_id = self.new_id(f"pat_{t.kind}", self.fps[t.channels[0][0]].ref)
        chains: list[Entry] = []
        for path in paths:
            seq = [path[0][0], *(link[2] for link in path)]
            cid = self.new_id("pat_chain", self.fps[seq[0]].ref)
            fields: Entry = {"links": [{"from": self.pin(a, p), "to": self.pin(b, q)} for a, p, b, q in path]}
            for t in tables:
                leads = {ch[0]: k for k, ch in enumerate(t.channels)}
                if t.kind == "array" and not t.order_from and set(leads) == set(seq):
                    order = [leads[r] for r in seq]
                    t.ids = [t.ids[k] for k in order]
                    t.channels = [t.channels[k] for k in order]
                    t.order_from = cid
                    fields["array"] = t.entry_id
                    break
            refs = " -> ".join(self.fps[r].ref for r in seq[:12])
            chains.append(self.entry(cid, "chain", f"daisy chain {refs}", **fields))
        banks = self.banks()
        rails = [e for t in tables for e in self.rails_of(t)]
        entries = [*map(self.table_entry, tables), *chains, *banks, *rails]
        return Detection(tuple(entries), tuple(self.listed))


def detect_patterns(static: BoardStatic, intent: Mapping[str, Any] | None = None) -> Detection:
    """Proposals for the board. ``intent`` is read for approved anchors and rails only (the edge and pitch of
    edge rails)."""
    return _Detector(static, intent or {}).run()
