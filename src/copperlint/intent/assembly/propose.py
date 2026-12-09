# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""The cluster proposer: a deterministic first draft of the assembly plan from the board, its facts and the
approved intent. Pure; reads no placement (facts are placement-independent), so the draft is the same for a
stripped and a placed board.

Levels: leaves (a seed and the parts a rule ties to it), function blocks (approved intent entries), sheet
blocks (schematic hierarchy), loose parts (fill stage). Leaves too big are split predictively, and so are
sheet blocks too big to stage as one body (along the ICs they serve: each cluster takes the untied parts
wired to it, the rest go to the fill).
Kind and domain come from approved intent entries first; without one, from the facts (``domain.py``).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import isqrt
from typing import Any, Final

from copperlint.core.model import BoardStatic, Footprint, intent_hash, static_hash
from copperlint.intent.assembly import domain as dm
from copperlint.intent.assembly import model
from copperlint.intent.assembly.params import Params
from copperlint.intent.assembly.ties import Tie, fill_leaves
from copperlint.intent.entries import entry_tokens
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.tokens import resolve_token

Box = tuple[int, int, int, int]

BLOCK_SECTIONS: Final = (
    "groups",
    "analog_channels",
    "data_converters",
    "regulators",
    "ldos",
    "power_stages",
    "references",
    "sensor_chains",
    "partitions",
)
MIN_SHEET_CHILDREN: Final = 2
"""(heuristic) a sheet with at least this many child clusters becomes a block."""
MAX_NET_PADS: Final = 64
"""Nets with more pads are left out of connectivity ordering (as the placer's initial placement does)."""
SHEET_OWN_LEAVES: Final = 2
"""(heuristic, fitted on the bench and the psu board) a sheet block may hold this many leaves' worth of
parts outside any leaf (``split.start_parts`` each) before the proposer splits it; at one leaf's worth the
split makes many more, smaller bodies and the placement got worse."""
WIRE_UNIT: Final = 1000
"""Weight of a two-part signal net when an oversized sheet block's untied parts join its clusters."""


def block_own_parts(params: Params) -> int:
    """The most parts outside any leaf a block holds before the proposer splits it (``SHEET_OWN_LEAVES``
    leaves' worth); the plan check reports it as ``limits.block_own_parts`` and flags a block past it."""
    return SHEET_OWN_LEAVES * params.split_start_parts


@dataclass(frozen=True, slots=True)
class Draft:
    plan: model.Plan
    doc: dict[str, Any]
    """The YAML-shaped mapping, deterministic."""
    ties: tuple[Tie, ...]
    """Every tie found, winning ones first; losing ties have ``lost`` set."""
    loose: tuple[int, ...]
    """Rows in no cluster (fill stage)."""
    notes: tuple[str, ...]


@dataclass(eq=False)
class _N:
    kind: str
    """``leaf`` or ``block``."""
    cid: str = ""
    anchor: int | None = None
    seed: int | None = None
    own: list[int] = field(default_factory=lambda: [])
    ties: dict[int, Tie] = field(default_factory=lambda: {})
    children: list[_N] = field(default_factory=lambda: [])
    parent: _N | None = None
    parts: frozenset[int] = frozenset()
    section: str | None = None
    entry_id: str | None = None
    list_index: int = 0
    sheet: str | None = None
    via: dict[int, str] = field(default_factory=lambda: {})
    label: str = ""
    note: str = ""
    wired: bool = False
    """A block a sheet split made: one cluster and the parts wired to it."""

    def rows(self) -> list[int]:
        out = list(self.own)
        for c in self.children:
            out.extend(c.rows())
        return out


def _hex(text: str, n: int) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


class _Ids:
    def __init__(self) -> None:
        self.used: set[str] = set()

    def hashed(self, prefix: str, text: str, suffix: str = "") -> str:
        for n in (10, 16):
            cid = f"{prefix}{_hex(text, n)}{suffix}"
            if cid not in self.used:
                self.used.add(cid)
                return cid
        raise ValueError(f"id collision for {text}")

    def named(self, name: str, fallback: str) -> str:
        cid = "".join(ch if ch.isalnum() or ch in "_.:-" else "_" for ch in name)[:48]
        if cid in self.used:
            cid = self.hashed("blk-", fallback)
        else:
            self.used.add(cid)
        return cid


def sheet_path(key: str) -> str:
    """Schematic sheet of a footprint key: the symbol path without its last segment; ``""`` for the root
    sheet and for board-only parts."""
    return key.rsplit("/", 1)[0] if key.startswith("/") else ""


def _parent_sheet(path: str) -> str:
    return path.rsplit("/", 1)[0]


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _common_sheet(paths: list[str]) -> str:
    if not paths:
        return ""
    parts = [p.split("/") for p in paths]
    out: list[str] = []
    for segs in zip(*parts, strict=False):
        if len(set(segs)) != 1:
            break
        out.append(segs[0])
    return "/".join(out)


def part_area(fp: Footprint) -> int:
    """Courtyard box area (nm^2) in the footprint frame; pad extents when it has no courtyard; 1 mm^2 else."""
    xs: list[int] = []
    ys: list[int] = []
    for poly in fp.courtyard_mount:
        xs.extend(int(v) for v in poly.pts[:, 0])
        ys.extend(int(v) for v in poly.pts[:, 1])
    if not xs:
        for p in fp.pads:
            xs.extend((p.at[0] - p.size[0] // 2, p.at[0] + p.size[0] // 2))
            ys.extend((p.at[1] - p.size[1] // 2, p.at[1] + p.size[1] // 2))
    if not xs:
        return 1_000_000_000_000
    return max(1, (max(xs) - min(xs)) * (max(ys) - min(ys)))


def body_width(static: BoardStatic, rows: list[int], params: Params) -> int:
    """Estimated width of a staged body: ``isqrt(sum of courtyard areas x 1.3)`` (heuristic)."""
    area = sum(part_area(static.footprints[r]) for r in rows) * params.area_factor_permille // 1000
    return isqrt(area)


def rail_chunks(
    static: BoardStatic, net_kind: Mapping[str, str], rest: Sequence[Tie], size: int
) -> list[tuple[int, list[Tie]]]:
    """The satellite leaves of ties a leaf has no room for: grouped by the first supply net (``power`` kind)
    each satellite touches, its rail, then in row order, at most ``size`` parts each. Each item is the
    lead row (the largest part) and the ties of the group, the lead's own tie included."""
    fps = static.footprints
    groups: dict[str, list[Tie]] = {}
    for t in rest:
        pads = fps[t.sat].pads
        nets = sorted({p.net for p in pads if p.net is not None and net_kind.get(p.net) == "power"})
        groups.setdefault(nets[0] if nets else "", []).append(t)
    out: list[tuple[int, list[Tie]]] = []
    for net in sorted(groups):
        g = sorted(groups[net], key=lambda t: t.sat)
        for i in range(0, len(g), size):
            part = g[i : i + size]
            lead = max(part, key=lambda t: (part_area(fps[t.sat]), fps[t.sat].key)).sat
            out.append((lead, part))
    return out


def propose_plan(
    static: BoardStatic,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any],
    params: Params,
    outline_box_nm: Box | None,
    *,
    board_file: str = "",
    at: str | None = None,
) -> Draft:
    """The draft plan. Only approved intent entries are read. ``board_file`` names the board in the plan."""
    return _Proposer(static, facts, intent, params, outline_box_nm).run(board_file, at)


class _Proposer:
    def __init__(
        self,
        static: BoardStatic,
        facts: Mapping[str, Any],
        intent: Mapping[str, Any],
        params: Params,
        box: Box | None,
    ) -> None:
        self.static = static
        self.facts = facts
        self.intent = intent
        self.params = params
        self.box = box
        self.fps = static.footprints
        roles = mx.roles_of(facts)
        self.role = {r: roles.get(fp.key, "") for r, fp in enumerate(self.fps)}
        self.net_kind = {str(n["name"]): str(n["kind"]) for n in mx.as_list(facts.get("nets"))}
        self.net_users: dict[str, set[int]] = {}
        """Rows of the ICs and connectors with a pad on each net."""
        for r, fp in enumerate(self.fps):
            if self.role[r] in ("ic", "connector"):
                for p in fp.pads:
                    if p.net is not None:
                        self.net_users.setdefault(p.net, set()).add(r)
        self.net_pads: dict[str, int] = {}
        for fp in self.fps:
            for pad in fp.pads:
                if pad.net is not None:
                    self.net_pads[pad.net] = self.net_pads.get(pad.net, 0) + 1
        self.ids = _Ids()
        self.notes: list[str] = []
        self._ties: tuple[Tie, ...] = ()

    # ------------------------------------------------------------------ pipeline

    def run(self, board_file: str, at: str | None) -> Draft:
        tieset = fill_leaves(self.static, self.facts, self.intent, self.params).tieset
        self.notes.extend(tieset.notes)
        units = self._leaves(tieset.ties)
        blocks = self._entry_blocks(units)
        self._nest(units, blocks)
        tops = [n for n in [*units, *blocks] if n.parent is None]
        sheets = self._sheet_blocks(tops)
        self._assign_loose(units, blocks, sheets)
        sheets = self._split_sheets(sheets)
        roots = [n for n in [*tops, *sheets] if n.parent is None]
        roots = self._collapse(roots)
        nodes = self._walk(roots)
        self._ties = tieset.ties
        doc = self._doc(roots, nodes, board_file, at)
        placed = {r for n in nodes for r in n.own}
        plan = model.load_plan(doc, self.static, self.intent)
        loose = tuple(r for r in range(len(self.fps)) if r not in placed)
        return Draft(plan, doc, (*tieset.ties, *tieset.lost), loose, tuple(sorted(set(self.notes))))

    # ------------------------------------------------------------------ leaves

    def _sat_sort(self, t: Tie) -> tuple[int, int]:
        return (t.rank, t.sat)

    def _leaves(self, ties: tuple[Tie, ...]) -> list[_N]:
        is_sat = {t.sat for t in ties}
        by_seed: dict[int, list[Tie]] = {}
        for t in ties:
            by_seed.setdefault(t.seed, []).append(t)
        seeds = set(by_seed)
        for r in range(len(self.fps)):
            if r in is_sat:
                continue
            if self.role[r] in ("ic", "connector", "crystal"):
                seeds.add(r)
        units: list[_N] = []
        for seed in sorted(seeds, key=lambda r: self.fps[r].key):
            sats = sorted(by_seed.get(seed, []), key=self._sat_sort)
            units.extend(self._unit(seed, sats))
        return units

    def _mk_leaf(self, seed: int, sats: list[Tie], cid: str, anchor: int) -> _N:
        n = _N("leaf", cid=cid, anchor=anchor, seed=seed)
        n.own = [seed, *(t.sat for t in sats)]
        n.ties = {t.sat: t for t in sats}
        n.parts = frozenset(n.own)
        return n

    def _unit(self, seed: int, sats: list[Tie]) -> list[_N]:
        p = self.params
        key = self.fps[seed].key
        members = [seed, *(t.sat for t in sats)]
        too_big = len(members) > p.split_start_parts
        wide = False
        if self.box is not None and len(members) >= 3:
            short = min(self.box[2] - self.box[0], self.box[3] - self.box[1])
            wide = body_width(self.static, members, p) * 1000 > p.split_max_body_share_permille * short
        if not (too_big or wide) or len(members) < 3:
            return [self._mk_leaf(seed, sats, self.ids.hashed("cl-", key), seed)]
        chunk = p.split_start_parts if too_big else max(2, (len(members) + 1) // 2)
        block = _N("block", cid="", anchor=seed)
        block.cid = self.ids.hashed("blk-", key)
        core_sats, rest = sats[: chunk - 1], sats[chunk - 1 :]
        core = self._mk_leaf(seed, core_sats, self.ids.hashed("cl-", key), seed)
        kids = [core]
        for k, (lead, part) in enumerate(rail_chunks(self.static, self.net_kind, rest, chunk), 1):
            cid = self.ids.hashed("cl-", key, f"-{k}")
            leaf = self._mk_leaf(lead, [t for t in part if t.sat != lead], cid, seed)
            leaf.own = [lead, *(t.sat for t in part if t.sat != lead)]
            leaf.ties = {t.sat: t for t in part}
            kids.append(leaf)
        for c in kids:
            c.parent = block
        block.children = kids
        block.parts = frozenset(members)
        return [block]

    # ------------------------------------------------------------------ function blocks

    def _entry_blocks(self, units: list[_N]) -> list[_N]:
        row_unit: dict[int, _N] = {}
        for u in units:
            for leaf in self._leaves_of(u):
                for r in leaf.own:
                    row_unit[r] = leaf
        blocks: list[_N] = []
        seen: list[frozenset[int]] = []
        idx = 0
        for si, section in enumerate(BLOCK_SECTIONS):
            for ei, e in enumerate(approved(self.intent, section)):
                idx += 1
                rows = frozenset(
                    r
                    for _, comp, _pin in entry_tokens(section, e)
                    if (r := resolve_token(self.static, self.intent, comp)) is not None
                )
                leaves = {id(row_unit[r]) for r in rows if r in row_unit}
                if len(rows) < 2 or (len(leaves) == 1 and all(r in row_unit for r in rows)):
                    continue
                if rows in seen:
                    self.notes.append(f"{section}/{e.get('id')}: same parts as an earlier block; dropped")
                    continue
                seen.append(rows)
                eid = str(e.get("id", f"e{ei}"))
                b = _N("block", parts=rows, section=section, entry_id=eid, list_index=si * 100000 + ei)
                b.cid = self.ids.named(f"blk-{section}-{eid}", f"{section}/{eid}")
                b.label = f"{section} {eid}"
                blocks.append(b)
        return blocks

    def _leaves_of(self, n: _N) -> list[_N]:
        if n.kind == "leaf":
            return [n]
        return [leaf for c in n.children for leaf in self._leaves_of(c)]

    def _minimal(self, cands: list[_N], what: str) -> _N | None:
        if not cands:
            return None
        mins = [b for b in cands if not any(o is not b and o.parts < b.parts for o in cands)]
        mins.sort(key=lambda b: b.list_index)
        if len(mins) > 1:
            self.notes.append(
                f"{what} is in overlapping blocks {', '.join(m.cid for m in mins)}; put under {mins[0].cid}"
            )
        return mins[0]

    def _nest(self, units: list[_N], blocks: list[_N]) -> list[_N]:
        roots: list[_N] = []
        for b in blocks:
            par = self._minimal([o for o in blocks if o is not b and b.parts < o.parts], b.cid)
            if par is not None:
                b.parent = par
                par.children.append(b)
        for u in units:
            holder = self._minimal(
                [b for b in blocks if u.anchor in b.parts],
                self.fps[u.anchor if u.anchor is not None else 0].ref,
            )
            if holder is not None:
                u.parent = holder
                holder.children.append(u)
        roots = [n for n in [*units, *blocks] if n.parent is None]
        return roots

    # ------------------------------------------------------------------ sheet blocks

    def _node_sheet(self, n: _N) -> str:
        if n.kind == "leaf" or n.anchor is not None:
            return sheet_path(self.fps[n.anchor if n.anchor is not None else n.own[0]].key)
        rows = n.rows() or sorted(n.parts)
        return _common_sheet([sheet_path(self.fps[r].key) for r in rows])

    def _sheet_blocks(self, roots: list[_N]) -> list[_N]:
        items: dict[str, list[_N]] = {}
        for n in sorted(roots, key=self._node_key):
            items.setdefault(self._node_sheet(n), []).append(n)
        made: list[_N] = []
        while True:
            pending = sorted((p for p in items if p != ""), key=lambda p: (-p.count("/"), p))
            if not pending:
                break
            path = pending[0]
            group = items.pop(path)
            up = _parent_sheet(path)
            if len(group) >= MIN_SHEET_CHILDREN:
                b = _N("block", sheet=path)
                b.cid = self.ids.hashed("sh-", path)
                b.label = f"sheet {path.rsplit('/', 1)[-1][:8]}"
                for c in group:
                    c.parent = b
                b.children = group
                made.append(b)
                items.setdefault(up, []).append(b)
            else:
                items.setdefault(up, []).extend(group)
        self._sheet_top = items.get("", [])
        return made

    def _node_key(self, n: _N) -> str:
        if n.anchor is not None:
            return self.fps[n.anchor].key
        return n.cid

    # ------------------------------------------------------------------ loose parts

    def _assign_loose(self, units: list[_N], blocks: list[_N], sheets: list[_N]) -> None:
        in_leaf = {r for u in units for leaf in self._leaves_of(u) for r in leaf.own}
        for r in range(len(self.fps)):
            if r in in_leaf:
                continue
            if self.role[r] == "mechanical":
                continue
            holder = self._minimal([b for b in blocks if r in b.parts], self.fps[r].ref)
            via = f"section:{holder.section}" if holder is not None and holder.section else "sheet"
            if holder is None:
                sp = sheet_path(self.fps[r].key)
                fits = [s for s in sheets if s.sheet is not None and _under(sp, s.sheet)]
                holder = max(fits, key=lambda s: (len(s.sheet or ""), s.cid), default=None)
            if holder is not None:
                holder.own.append(r)
                holder.via[r] = via

    # ------------------------------------------------------------------ sheet split

    def _sheet_over(self, b: _N) -> str | None:
        """Why a sheet block is too big to stage as one body, else ``None``: more parts outside any leaf
        than ``SHEET_OWN_LEAVES`` leaves hold (the block stages them from scratch, as it stages a leaf;
        ``split.start_parts`` each), or a body wider than ``split.max_body_share`` of the outline's shorter
        side. Both come from the numbers the plan check reports as its ``limits`` (``leaf_parts``,
        ``wide_mm``)."""
        p = self.params
        most = block_own_parts(p)
        if len(b.own) > most:
            return f"{len(b.own)} parts outside any leaf, over {most} ({SHEET_OWN_LEAVES} leaves)"
        if self.box is not None:
            short = min(self.box[2] - self.box[0], self.box[3] - self.box[1])
            width = body_width(self.static, b.rows(), p)
            if width * 1000 > p.split_max_body_share_permille * short:
                share = p.split_max_body_share_permille / 10
                return f"body {width / 1e6:.1f} mm wide, over {share:g} % of the outline's shorter side"
        return None

    def _split_sheets(self, sheets: list[_N]) -> list[_N]:
        """Split each sheet block too big to stage as one body (``_sheet_over``), deepest first, along the
        ICs it serves: the block is not made; in its place stand its child clusters (one per IC with the parts
        a rule ties to it, or a sub-sheet), and each of its own parts (no rule ties them to a seed) joins the
        child it is wired to (``_wire``) in a small block around that child, up to ``split.start_parts`` of
        them. Parts wired to no child, or past that limit, go to the fill stage, which places them by their
        nets. Every cluster that takes the block's place says why in its note. Returns the sheet blocks kept
        and the blocks the split made."""
        kept: list[_N] = []
        for b in sheets:  # deepest sheet first (``_sheet_blocks`` order)
            why = self._sheet_over(b)
            if why is None:
                kept.append(b)
                continue
            parts, wired, loose = self._wire(b, why)
            self.notes.append(
                f"{b.label} ({b.sheet}): split, {why}; {len(parts)} clusters take its place, {wired} of its "
                f"{len(b.own)} untied parts with the cluster they are wired to, {loose} to the fill"
            )
            if b.parent is not None:
                sibs = b.parent.children
                i = sibs.index(b)
                sibs[i : i + 1] = parts
            for c in parts:
                c.parent = b.parent
            kept.extend(c for c in parts if c.wired and c not in kept)
            b.children = []
            b.own = []
            b.parent = None
        return kept

    def _signal_nets(self, row: int) -> set[str]:
        """The part's signal nets that order connectivity (``MAX_NET_PADS``)."""
        return {
            p.net
            for p in self.fps[row].pads
            if p.net is not None
            and self.net_kind.get(p.net, "signal") == "signal"
            and self.net_pads.get(p.net, 0) <= MAX_NET_PADS
        }

    def _rail_nets(self, row: int) -> set[str]:
        """The part's power rails (no ground)."""
        nets = (p.net for p in self.fps[row].pads if p.net is not None)
        return {n for n in nets if self.net_kind.get(n) == "power"}

    def _on_rails(
        self, kids: list[_N], home: Mapping[int, tuple[int, int, int, str]]
    ) -> dict[str, dict[int, int]]:
        """Rail -> child -> the child's pads on it (its parts and the parts that joined it)."""
        out: dict[str, dict[int, int]] = {}
        for i, c in enumerate(kids):
            for r in [*c.rows(), *(r for r, h in home.items() if h[0] == i)]:
                for n in (p.net for p in self.fps[r].pads if p.net is not None):
                    if self.net_kind.get(n) == "power":
                        k = out.setdefault(n, {})
                        k[i] = k.get(i, 0) + 1
        return out

    def _wire_round(
        self, left: list[int], rnd: int, nets: Mapping[int, set[str]], reach: Mapping[str, Mapping[int, int]]
    ) -> dict[int, tuple[int, int, int, str]]:
        """One round of ``_wire``: each part in ``left`` and the child it shares the most weight with over
        ``nets`` (a net of ``k`` pads weighs ``1000 // (k - 1)`` times the child's count in ``reach``),
        ties to the child listed first, and the net that weighs most."""
        got: dict[int, tuple[int, int, int, str]] = {}
        for r in left:
            weight: dict[int, int] = {}
            via: dict[int, tuple[int, str]] = {}
            for n in sorted(nets[r]):
                for i, k in reach.get(n, {}).items():
                    w = k * WIRE_UNIT // max(1, self.net_pads[n] - 1)
                    weight[i] = weight.get(i, 0) + w
                    if w > via.get(i, (0, ""))[0]:
                        via[i] = (w, n)
            if weight:
                i = max(weight, key=lambda i: (weight[i], -i))
                got[r] = (i, rnd, -weight[i], via[i][1])
        return got

    def _wire(self, b: _N, why: str) -> tuple[list[_N], int, int]:
        """The clusters that take an oversized sheet block's place, the number of its own parts they hold
        and the number left to the fill. A part joins the child it shares the most signal net weight with
        (a net of ``k`` parts weighs ``1000 // (k - 1)``, so a direct two-part net outweighs a bus), through
        nets the child's parts are on, or, round by round, through a part that already joined it; ties go to
        the child listed first. Each child keeps at most ``split.start_parts`` of them, strongest first (an
        earlier round, then more weight, then the key); its member ``via`` names the net (``wired:<net>``).
        When no signal net places another part, the power rails do, for one round: a part joins the child
        with the most pads on its rails (each weighs ``1000 // (k - 1)`` on a rail of ``k`` pads; ground
        is not a rail; ``rail:<net>``), so a bulk or filter capacitor or a ferrite goes with the IC it feeds,
        and the signal nets go on from there. A child that is itself the block of an earlier split takes
        them as its own parts; any other child is wrapped in a new block with them."""
        limit = self.params.split_start_parts
        kids = list(b.children)
        reach: dict[str, dict[int, int]] = {}
        """Net -> the children it reaches (by signal nets each counts once)."""
        for i, c in enumerate(kids):
            for r in c.rows():
                for n in self._signal_nets(r):
                    reach.setdefault(n, {})[i] = 1
        home: dict[int, tuple[int, int, int, str]] = {}
        """Row -> (child, round, -weight, net)."""
        rails: set[int] = set()
        left = sorted(b.own, key=lambda r: self.fps[r].key)
        rnd = 0
        while left:
            got = self._wire_round(left, rnd, {r: self._signal_nets(r) for r in left}, reach)
            if not got:  # no signal net reaches a child: the rails decide, then the signal nets go on
                on_rails = self._on_rails(kids, home)
                got = self._wire_round(left, rnd, {r: self._rail_nets(r) for r in left}, on_rails)
                rails.update(got)
            if not got:
                break
            for r, h in got.items():
                home[r] = h
                for n in self._signal_nets(r):
                    reach.setdefault(n, {})[h[0]] = 1
            left = [r for r in left if r not in got]
            rnd += 1
        loose = len(left)
        wired = 0
        out: list[_N] = []
        for i, c in enumerate(kids):
            mine = sorted(
                (r for r in home if home[r][0] == i), key=lambda r: (*home[r][1:3], self.fps[r].key)
            )
            room = max(0, limit - len(c.own)) if c.wired else limit
            take = mine[:room]
            loose += len(mine) - len(take)
            wired += len(take)
            vias = {r: f"{'rail' if r in rails else 'wired'}:{home[r][3]}" for r in take}
            if not take:
                c.note = c.note or f"split from {b.label}: {why}"
                out.append(c)
            elif c.wired:
                c.own.extend(take)
                c.via.update(vias)
                out.append(c)
            else:
                name = self.fps[c.anchor].ref if c.anchor is not None else (c.label or c.cid)
                s = _N("block", cid=self.ids.hashed("sh-", f"{b.sheet}#{self._node_key(c)}"), wired=True)
                s.label = f"{name} and wired parts"[: model.LABEL_MAX]
                s.note = f"split from {b.label}: {why}; holds the parts wired to {name}"
                s.own, s.via, s.children = take, vias, [c]
                c.parent = s
                out.append(s)
        return out, wired, loose

    @staticmethod
    def _walk(roots: list[_N]) -> list[_N]:
        out: list[_N] = []

        def walk(n: _N) -> None:
            out.append(n)
            for c in n.children:
                walk(c)

        for r in roots:
            walk(r)
        return out

    # ------------------------------------------------------------------ collapse

    def _collapse(self, roots: list[_N]) -> list[_N]:
        """Drop empty blocks; a block with one child and no own members is replaced by the child."""
        changed = True
        while changed:
            changed = False
            for n in self._walk(roots):
                if n.kind != "block" or n.own:
                    continue
                if len(n.children) > 1:
                    continue
                sibs = n.parent.children if n.parent is not None else roots
                i = sibs.index(n)
                if n.children:
                    child = n.children[0]
                    child.parent = n.parent
                    sibs[i] = child
                else:
                    del sibs[i]
                changed = True
                break
        for n in self._walk(roots):
            if n.kind == "block" and not n.children and n.own:
                n.seed = max(n.own, key=lambda r: (part_area(self.fps[r]), self.fps[r].key))
        return roots

    # ------------------------------------------------------------------ kind, domain

    def _sets(self) -> None:
        def parts_of(section: str, field_name: str | None = None) -> set[int]:
            out: set[int] = set()
            for e in approved(self.intent, section):
                for loc, comp, pin in entry_tokens(section, e):
                    if field_name is not None and (loc != field_name or pin is not None):
                        continue
                    r = resolve_token(self.static, self.intent, comp)
                    if r is not None:
                        out.add(r)
            return out

        self.conv = parts_of("data_converters", "part")
        self.refs = parts_of("references", "part")
        self.power = (
            parts_of("regulators", "ic") | parts_of("ldos", "ic") | parts_of("power_stages", "driver")
        )
        self.switchers = parts_of("regulators", "ic") | parts_of("power_stages", "driver")
        self.channel = parts_of("analog_channels")
        self.anchored = parts_of("anchors", "component")
        self.edge_conn = {
            r
            for c in mx.as_list(self.facts.get("connectors"))
            if c.get("edge_candidate")
            and (r := self.static.index.get(str(as_map(c.get("component")).get("id")))) is not None
        }
        self.partition_kind: dict[int, set[str]] = {}
        for e in approved(self.intent, "partitions"):
            kind = e.get("kind")
            if kind not in ("analog", "digital", "power"):
                continue
            for _loc, comp, _pin in entry_tokens("partitions", e):
                r = resolve_token(self.static, self.intent, comp)
                if r is not None:
                    self.partition_kind.setdefault(r, set()).add(str(kind))
        self.ground_roles: list[tuple[str, set[str]]] = []
        for e in approved(self.intent, "ground_domains"):
            for d in mx.as_list(e.get("domains")):
                role = str(as_map(d).get("role", "other"))
                self.ground_roles.append((role, set(mx.expand_nets(self.static, as_map(d).get("nets")))))
        self.crystal_seed = {t for t in self._ties if t.via == "crystal"}

    def _regulator_like(self, seed: int) -> bool:
        """A power output pin on a supply net that is not a reference and that another IC or a connector
        also uses: the part makes a board rail (an internal regulator's capacitor pin reaches no other IC)."""
        return any(
            p.pintype == "power_out"
            and p.net is not None
            and self.net_kind.get(p.net) == "power"
            and not dm.is_reference_rail(p.net)
            and any(u != seed for u in self.net_users.get(p.net, ()))
            for p in self.fps[seed].pads
        )

    def _rails(self, seed: int) -> str | None:
        """Domain the names of the part's ground nets and of the supply nets on its supply pins give (an
        enable or common pin tied to a rail says nothing)."""
        fp = self.fps[seed]
        bare = all(p.pintype is None and p.pinfunction is None for p in fp.pads)
        return dm.rail_domain(
            p.net
            for p in fp.pads
            if p.net is not None
            and (
                self.net_kind.get(p.net) == "ground"
                or (self.net_kind.get(p.net) == "power" and (bare or dm.is_supply_pin(p)))
            )
        )

    def _leaf_kind(self, seed: int) -> str:
        if seed in self.conv:
            return "converter"
        if seed in self.refs:
            return "reference"
        if seed in self.power:
            return "power"
        if self.role[seed] == "crystal" or any(t.seed == seed for t in self.crystal_seed):
            return "clock"
        if self.role[seed] == "connector":
            return "connector"
        if seed in self.channel:
            return "analog_fe"
        # no approved entry says what the IC is: the facts (heuristic)
        if self.role[seed] == "ic":
            dom = self._facts_domain(seed)
            if dom == "power":
                return "power"
            if self._rails(seed) == "mixed":
                return "converter"  # analog and digital supply pins on one part
            if dom == "analog":
                return "analog_fe"
        return "digital"

    def _facts_domain(self, seed: int) -> str | None:
        """Domain from the facts alone: a power output pin that feeds a rail, supply and ground net names,
        the sheet name."""
        if self.role[seed] == "ic" and self._regulator_like(seed):
            return "power"
        sheet = dm.sheet_domain(self.fps[seed])
        if sheet == "power":
            return sheet  # the analog or digital rails on a power sheet are the ones its parts make
        rails = self._rails(seed)
        return rails if rails is not None else sheet

    def _seed_domain(self, seed: int) -> str | None:
        kinds = self.partition_kind.get(seed)
        if kinds:
            return next(iter(kinds)) if len(kinds) == 1 else "mixed"
        roles: set[str] = set()
        for pad in self.fps[seed].pads:
            if pad.net is not None and self.net_kind.get(pad.net) == "ground":
                roles.update(
                    r
                    for r, nets in self.ground_roles
                    if pad.net in nets and r in ("analog", "digital", "power")
                )
        if roles:
            return next(iter(roles)) if len(roles) == 1 else "mixed"
        # approved entries that name the part's function
        if seed in self.power:
            return "power"
        if seed in self.conv:
            return "mixed"
        if seed in self.refs or seed in self.channel:
            return "analog"
        dom = self._facts_domain(seed)
        if dom is None and (self.role[seed] == "crystal" or any(t.seed == seed for t in self.crystal_seed)):
            return "digital"
        return dom

    def _node_domain(self, n: _N) -> str | None:
        if n.children:
            doms = {d for c in n.children if (d := self._node_domain(c)) is not None}
            if doms:
                return next(iter(doms)) if len(doms) == 1 else "mixed"
        if n.seed is not None:
            return self._seed_domain(n.seed)
        if n.sheet is not None:
            # a sheet block whose children say nothing: the sheet name of a part on that sheet
            on = [r for r in n.own if sheet_path(self.fps[r].key) == n.sheet]
            return dm.sheet_domain(self.fps[on[0]]) if on else None
        return None

    # ------------------------------------------------------------------ order

    def _tier(self, n: _N) -> tuple[int, int]:
        if n.kind == "leaf":
            s = n.seed if n.seed is not None else n.own[0]
            if s in self.anchored or s in self.edge_conn:
                return (0, 0)
            kind = self._leaf_kind(s)
            if kind in ("converter", "reference"):
                return (1, 0)
            if kind == "clock":
                return (2, 0)
            if kind == "power":
                return (3, 0 if s in self.switchers else 1)
            if kind == "analog_fe":
                return (4, 0)
            return (5, 0)
        tiers = [self._tier(c) for c in n.children]
        for r in n.own:
            if r in self.anchored:
                tiers.append((0, 0))
        return min(tiers, default=(5, 0))

    def _nets_of(self, n: _N) -> frozenset[str]:
        out: set[str] = set()
        for r in n.rows():
            for pad in self.fps[r].pads:
                if (
                    pad.net is not None
                    and self.net_kind.get(pad.net, "signal") == "signal"
                    and self._pads[pad.net] <= MAX_NET_PADS
                ):
                    out.add(pad.net)
        return frozenset(out)

    def _order(self, roots: list[_N]) -> None:
        self._pads: dict[str, int] = {}
        for fp in self.fps:
            for pad in fp.pads:
                if pad.net is not None:
                    self._pads[pad.net] = self._pads.get(pad.net, 0) + 1
        self._sets()
        self._order_group(roots)

    def _order_group(self, group: list[_N]) -> None:
        nets = {id(n): self._nets_of(n) for n in group}
        tiers = {id(n): self._tier(n) for n in group}
        todo = sorted(group, key=lambda n: (tiers[id(n)], n.cid))
        seen: set[str] = set()
        ranked: list[_N] = []
        for tier in sorted({tiers[id(n)][0] for n in todo}):
            rest = [n for n in todo if tiers[id(n)][0] == tier]
            while rest:
                best = min(rest, key=lambda n: (tiers[id(n)][1], -len(nets[id(n)] & seen), n.cid))
                rest.remove(best)
                ranked.append(best)
                seen |= nets[id(best)]
        for i, n in enumerate(ranked):
            self._rank[id(n)] = min(10 * i, 9999)
        for n in group:
            self._order_group(n.children)

    _rank: dict[int, int] = {}

    # ------------------------------------------------------------------ document

    def _member(self, n: _N, r: int) -> dict[str, Any]:
        m: dict[str, Any] = {"id": self.fps[r].key, "ref": self.fps[r].ref}
        t = n.ties.get(r)
        if t is not None:
            m["tie"] = t.rule
            m["via"] = t.via
        elif r in n.via:
            m["via"] = n.via[r]
        return m

    def _doc(self, roots: list[_N], nodes: list[_N], board_file: str, at: str | None) -> dict[str, Any]:
        self._rank = {}
        self._order(roots)
        clusters: list[dict[str, Any]] = []
        for n in nodes:
            seed = n.seed
            if n.kind == "leaf" and seed is None:
                seed = n.own[0]
            c: dict[str, Any] = {
                "id": n.cid,
                "label": n.label or (self.fps[seed].ref if seed is not None else n.cid),
                "parent": n.parent.cid if n.parent is not None else None,
                "kind": self._leaf_kind(seed) if n.kind == "leaf" and seed is not None else "block",
                "domain": self._node_domain(n)
                if n.kind == "block"
                else self._seed_domain(n.seed if n.seed is not None else n.own[0]),
                "seed": None
                if seed is None or (n.kind == "block" and n.children)
                else {"id": self.fps[seed].key, "ref": self.fps[seed].ref},
                "members": [self._member(n, r) for r in sorted(n.own, key=lambda r: self.fps[r].key)],
                "region": None,
                "order": self._rank[id(n)],
                "slack_mm": None,
                "status": "todo",
                "origin": "proposer",
                "note": n.note,
            }
            clusters.append(c)
        doc: dict[str, Any] = {
            "schema": model.SCHEMA,
            "board": {
                "file": board_file,
                "static_hash": str(self.facts.get("static_hash") or static_hash(self.static)),
            },
            "intent_hash": intent_hash(self.intent),
            "params": self.params.to_doc(),
            "clusters": clusters,
            "regions": [],
            "review": {"state": "none", "by": None, "at": None, "plan_hash": None},
            "changed": {"by": "proposer", "at": at, "tool": "propose_assembly"},
        }
        return model.normalize(doc, self.static)
