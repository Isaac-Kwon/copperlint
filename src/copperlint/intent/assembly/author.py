# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
"""A plan the planner authors in one call (``propose_assembly {start: "planner", plan}``). Pure.

The planner reads the documentation, datasheets and schematic and writes the whole grouping; the code checks
it as a whole (every problem at once), resolves members (a symbol path, or a reference designator), and,
with ``fill``, lets the automation place the small parts the planner left on a block (``ties.fill_leaves``:
decaps, regulator and dedicated-pin parts tied to their IC). A group with children is a block; a group
without children is a leaf, built around ``seed``, else a held part or an IC. The fill takes only a block's
own members: it forms new leaves under that block or adds them to a planner leaf below it. It never moves a
part across a group boundary and never moves a part the planner put in a leaf (those are pinned: seeds
only). Parts no group names stay loose and are reported as unassigned.

The spec (YAML text or the same object)::

    order: [root group ids in assembly order]
    groups:
      - id: blk-power            # letters, digits, _ . : -
        label: Power             # optional; kind (default block), domain, note, region, slack_mm
        members: [C1613, C1615]  # a block's own members: support passives for the fill
        order: [ldo1, entry]     # child ids in order (or an integer: this group's own order)
        children:
          - id: ldo1
            seed: U1604          # optional; default: a held part (untrusted: not), an IC, the first
            members: [U1604, C1604, {ref: C1622, reason: AVDD12 output cap}]
            member_slack: {C1604: 2.0}
          - {id: edge, single: true, single_reason: card-edge anchor, members: [U1801]}
      - {id: sh-io, block: true, members: [U7, C7]}   # a block without children: the fill may form
                                 # leaves in it; none formed: a leaf, seeded after the fill
      - id: blk-ch2              # a mirror: a copy of blk-ch1 and its subtree (``mirror.py``)
        mirror: {of: blk-ch1}    # by sheet instance; or offset: 600; map: {R14: R17}; skip: [U9]
    unassigned_ok: [J5, {ref: MH1, reason: mounting hole}]   # parts meant to stay loose
    params: {...}                # optional, as the params op
    regions: [...]               # optional: set_region's forms, or a corner, an edge end, a span of an edge
                                 # (``regions.py``: expanded into polygons on the outline's box)

With ``fill: "graph"`` the fill then also adds the graph's high- and medium-confidence dependents (series
parts, dividers, pull-ups: ``graph.py``) that are still a block's own members to the leaf below that block
holding their master, while the leaf stays within ``split.start_parts`` parts.

``Authored.report`` says what the fill did, part by part (``report.py`` pages it for a tool result).
"""

from __future__ import annotations

import re
import reprlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import yaml
from yaml.composer import ComposerError

from copperlint.core.model import BoardStatic, intent_hash, static_hash
from copperlint.intent.assembly import edits, mirror, model, ties
from copperlint.intent.assembly import graph as ng
from copperlint.intent.assembly import regions as rg
from copperlint.intent.assembly.params import ParamError, Params, from_doc
from copperlint.intent.assembly.propose import rail_chunks
from copperlint.rules.builtin._prox import facts_nets
from copperlint.rules.tokens import resolve

SPEC_TEXT_MAX: Final = 262_144
"""Longest spec text (a 640-part board with notes is about 60 kB)."""
TOP_KEYS: Final = ("order", "groups", "unassigned_ok", "params", "regions", "schema_hint")
"""``schema_hint`` is free text for the reader and is ignored."""
GROUP_KEYS: Final = (
    "id",
    "label",
    "kind",
    "domain",
    "note",
    "region",
    "slack_mm",
    "order",
    "members",
    "member_slack",
    "member_slack_mm",
    "children",
    "seed",
    "leaf",
    "block",
    "single",
    "single_reason",
    "mirror",
    *mirror.PATTERN_KEYS,
)
MAX_ERRORS: Final = 50
"""The check stops at this many problems (the work runs under the session's write lock)."""
MAX_GROUPS: Final = 2000
MAX_TOKENS: Final = 20_000
"""Most part names (members, seeds, slack keys, ``unassigned_ok``) in one spec."""
MAX_YAML_DEPTH: Final = 64
"""Deepest YAML nesting the loader builds (groups nest at most ``model.MAX_DEPTH`` levels)."""
QUOTE_MAX: Final = 80
"""Longest value or path an error message quotes."""
TOKEN_MAX: Final = model.TOKEN_MAX
_ID_CHARS: Final = re.compile(r"[^A-Za-z0-9_.:-]")
_GROUND: Final = re.compile(r"^/?(GND|[ADP]GND|GND[ADP]?|VSS|0V)$", re.IGNORECASE)
"""A ground net by name, for facts without net kinds (tests, a board read without them)."""

FillFn = Callable[
    [BoardStatic, Mapping[str, Any], Mapping[str, Any], Params, Sequence[ties.Group]], ties.Fill
]
"""The fill: ``ties.fill_leaves`` (tests pass a stand-in)."""


class SpecError(Exception):
    """The spec has problems; ``errors`` lists every one found (``{path, code, message}``), at most
    ``MAX_ERRORS`` (``stopped``: the check stopped there)."""

    def __init__(self, errors: list[dict[str, str]], stopped: bool = False) -> None:
        super().__init__(f"{len(errors)} problem(s) in the plan spec")
        self.errors = errors[:MAX_ERRORS]
        self.stopped = stopped


class _Full(Exception):
    """Raised by ``_Builder.err`` at ``MAX_ERRORS``: the check stops."""


class _Loader(yaml.SafeLoader):
    """Safe YAML without anchors or aliases (no expansion bombs) and with a nesting limit."""

    def compose_node(self, parent: Any, index: Any) -> Any:  # pyright: ignore[reportIncompatibleMethodOverride]
        if self.check_event(yaml.AliasEvent):
            raise ComposerError(None, None, "aliases are not allowed", self.peek_event().start_mark)
        ev = self.peek_event()
        if getattr(ev, "anchor", None) is not None:
            raise ComposerError(None, None, "anchors are not allowed", ev.start_mark)
        depth = getattr(self, "_depth", 0)
        if depth >= MAX_YAML_DEPTH:
            raise ComposerError(None, None, "nested too deep", ev.start_mark)
        self._depth = depth + 1
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth = depth


def _q(v: Any) -> str:
    """A value quoted in an error, cut to ``QUOTE_MAX``."""
    text = v if isinstance(v, str) else reprlib.repr(v)
    return text if len(text) <= QUOTE_MAX else text[: QUOTE_MAX - 3] + "..."


@dataclass
class Authored:
    doc: dict[str, Any]
    unassigned: list[str]
    """Refs of the parts no group names and ``unassigned_ok`` does not list, sorted."""
    accepted: int
    """Parts left loose on purpose (``unassigned_ok``)."""
    filled: dict[str, int] = field(default_factory=lambda: {"leaves": 0, "parts": 0})
    report: dict[str, Any] = field(default_factory=lambda: {})
    """What the fill did and every warning, uncut: ``summary``, ``warnings``, ``lost``, ``loose``,
    ``leaves`` and ``mirrors`` (see ``_report``). Built from the same data the plan is, in plan order."""
    warnings: list[dict[str, Any]] = field(default_factory=lambda: [])
    """One per code, in the order the codes first appear: ``{code, count, detail}`` (the first detail)."""


def parse(spec: Any) -> Mapping[str, Any]:
    """The spec object from YAML / JSON text or an object."""
    if isinstance(spec, str):
        if len(spec) > SPEC_TEXT_MAX:
            raise SpecError([_e("plan", "invalid_plan", f"longer than {SPEC_TEXT_MAX} characters")])
        try:
            spec = yaml.load(spec, Loader=_Loader)  # noqa: S506 (a SafeLoader without anchors)
        except (yaml.YAMLError, RecursionError) as exc:
            msg = str(exc).replace("\n", " ")
            raise SpecError([_e("plan", "invalid_plan", f"not YAML or JSON: {msg[:200]}")]) from exc
    if not isinstance(spec, Mapping):
        raise SpecError([_e("plan", "invalid_plan", "the plan spec must be a mapping with groups")])
    return spec


def _e(path: str, code: str, message: str) -> dict[str, str]:
    return {"path": _q(path), "code": code, "message": message[:300]}


@dataclass
class _G:
    path: str
    id: str
    parent: str | None
    raw: Mapping[str, Any]
    rows: list[int] = field(default_factory=lambda: [])
    reasons: dict[int, str] = field(default_factory=lambda: {})
    children: list[str] = field(default_factory=lambda: [])
    order: int = 0
    single: bool = False
    block: bool = False
    """``block: true``: the fill treats the group as a block even without children."""


class _Builder:
    def __init__(self, static: BoardStatic, intent: Mapping[str, Any]) -> None:
        self.static = static
        self.intent = intent
        self.errors: list[dict[str, str]] = []
        self.groups: dict[str, _G] = {}
        self.listed: list[str] = []
        self.where: dict[int, str] = {}
        """Row to the path that names it (duplicates are errors)."""
        self.tokens = 0
        self.warnings: list[dict[str, str]] = []
        self.paths: dict[int, str] = {}
        """``id()`` of a group a mirror copied -> the path its errors name."""
        self.failed: set[int] = set()
        """``id()`` of the stand-in of a mirror that failed (its errors are reported already)."""
        self.mirrors: list[dict[str, Any]] = []
        self.regions: list[dict[str, Any]] = []
        """The spec's regions in the contract's forms (``regions.expand``)."""

    def err(self, path: str, message: str, code: str = "invalid_plan") -> None:
        self.errors.append(_e(path, code, message))
        if len(self.errors) >= MAX_ERRORS:
            raise _Full

    def warn(self, code: str, detail: str) -> None:
        self.warnings.append({"code": code, "detail": detail})

    def tick(self, path: str) -> None:
        self.tokens += 1
        if self.tokens > MAX_TOKENS:
            self.err(path, f"more than {MAX_TOKENS} part names in the spec (mirrors count twice)")
            raise _Full

    def row(self, path: str, token: Any) -> int | None:
        self.tick(path)
        if not isinstance(token, str) or not token or len(token) > TOKEN_MAX:
            self.err(path, f"not a reference or symbol path: {_q(token)}", "unknown_component")
            return None
        res = resolve(self.static, self.intent, token)
        if res.row is None:
            code = "ambiguous_ref" if res.note and "shared by" in res.note else "unknown_component"
            self.err(path, _q(res.note or f"no component {token}"), code)
        return res.row

    def claim(self, path: str, row: int) -> bool:
        if row in self.where:
            self.err(path, f"{self.static.footprints[row].ref} is also at {self.where[row]}")
            return False
        self.where[row] = path
        return True

    def group(self, raw: Any, path: str, parent: str | None, depth: int = 0) -> None:
        if not isinstance(raw, Mapping):
            self.err(path, "a group must be a mapping")
            return
        path = self.paths.get(id(raw), path)
        if depth > model.MAX_DEPTH:
            self.err(path, f"groups nest at most {model.MAX_DEPTH + 1} levels")
            return
        if len(self.listed) >= MAX_GROUPS:
            self.err(path, f"more than {MAX_GROUPS} groups")
            raise _Full
        for k in raw:
            if k not in GROUP_KEYS:
                self.err(f"{path}.{_q(k)}", f"unknown field; fields: {', '.join(GROUP_KEYS)}")
        gid = raw.get("id")
        if not isinstance(gid, str) or not model.ID_RE.match(gid):
            self.err(f"{path}.id", f"needs an id like blk-power (letters, digits, _.:-): {_q(gid)}")
            return
        if gid in self.groups:
            why = ""
            if ".mirror(" in path:
                why = "; a mirror names a copy by putting its id in place of the source id, or before it"
            self.err(f"{path}.id", f"duplicate group id (also {self.groups[gid].path}){why}")
            return
        g = _G(path, gid, parent, raw)
        self.groups[gid] = g
        self.listed.append(gid)
        if id(raw) in self.failed:
            return
        members = raw.get("members") or []
        if not isinstance(members, list):
            self.err(f"{path}.members", "must be a list")
            members = []
        for j, m in enumerate(members):
            mp = f"{path}.members[{j}]"
            token, reason = (
                (m.get("ref") or m.get("id"), m.get("reason")) if isinstance(m, Mapping) else (m, None)
            )
            r = self.row(mp, token)
            if r is not None and self.claim(mp, r):
                g.rows.append(r)
                if isinstance(reason, str) and reason:
                    g.reasons[r] = reason[: model.TEXT_MAX]
        kids = raw.get("children") or []
        if not isinstance(kids, list):
            self.err(f"{path}.children", "must be a list")
            kids = []
        for j, k in enumerate(kids):
            before = len(self.listed)
            self.group(k, f"{path}.children[{j}]", gid, depth + 1)
            if len(self.listed) > before:
                g.children.append(self.listed[before])

    def orders(self, ids: list[str], spec_order: Any, path: str) -> None:
        """``order`` values for siblings ``ids``: listed ones first (10, 20, ...), then the rest in spec
        order; a group's own integer ``order`` wins."""
        listed: list[str] = []
        if spec_order is not None and not isinstance(spec_order, int):
            if not isinstance(spec_order, list):
                self.err(path, "must be a list of ids (or an integer for the group's own order)")
            else:
                for j, x in enumerate(spec_order):
                    if not isinstance(x, str) or x not in ids:
                        self.err(f"{path}[{j}]", f"{_q(x)} is not a group at this level")
                    elif x not in listed:
                        listed.append(x)
        rest = [x for x in ids if x not in listed]
        for i, gid in enumerate(listed + rest):
            own = self.groups[gid].raw.get("order")
            self.groups[gid].order = (
                own if isinstance(own, int) and not isinstance(own, bool) else min(10 * i, 9999)
            )


def _fill_groups(b: _Builder) -> tuple[list[ties.Group], dict[int, str]]:
    """What the fill is offered: one ``ties.Group`` per block with own members. The block's own members are
    plain (the fill may gather them); the members of every planner leaf below it are pinned (seeds only), so
    a support part on a block can join an IC in a leaf below that block, never a part outside it. A leaf
    belongs to the nearest block above it that has own members. Also returns pinned row -> planner leaf."""
    pinned: dict[str, set[int]] = {}
    leaf_of: dict[int, str] = {}
    for gid in b.listed:
        g = b.groups[gid]
        if g.children or g.block or g.single:  # a leaf marked single takes no parts from the fill
            continue
        up = g.parent
        while up is not None and not b.groups[up].rows:
            up = b.groups[up].parent
        if up is None:
            continue
        pinned.setdefault(up, set()).update(g.rows)
        leaf_of.update(dict.fromkeys(g.rows, gid))
    out: list[ties.Group] = []
    for gid in b.listed:
        g = b.groups[gid]
        if (g.children or g.block) and g.rows:
            pins = frozenset(pinned.get(gid, ()))
            out.append(ties.Group(gid, frozenset(g.rows) | pins, pins))
    return out, leaf_of


@dataclass
class _Rec:
    """What ``_apply_fill`` did, for the report (rows, not text)."""

    leaves: list[dict[str, Any]] = field(default_factory=lambda: [])
    lost: list[tuple[int, int, ties.Tie, str]] = field(default_factory=lambda: [])
    """``(part row, master row, tie, why)``."""
    rejected: dict[int, int] = field(default_factory=lambda: {})
    """Part row -> the seed row of the rejected leaf it was offered to."""
    shared: int = 0
    offered: Sequence[ties.Group] = ()
    held_out: dict[int, tuple[str, str]] = field(default_factory=lambda: {})
    holder: dict[int, str] = field(default_factory=lambda: {})
    """Row -> the leaf the fill put it in (a new leaf's seed too)."""
    graph: list[dict[str, Any]] | None = None
    """``fill: graph``: per leaf, the graph dependents added ``{leaf, block, master, add: [{ref, why,
    conf}]}``; ``None`` without it."""
    room: dict[int, tuple[str, str]] = field(default_factory=lambda: {})
    """Part row -> ``(leaf, master ref)``: a graph dependent left on its block for the leaf's part limit."""
    split: int = 0
    """Tied parts the leaf limit sent from their seed's leaf to a satellite leaf (``split_from``)."""


_ALT: Final = frozenset({ties.RANK_SHARED_ALT, ties.RANK_REGPIN_ALT})


def _apply_fill(
    clusters: dict[str, dict[str, Any]],
    b: _Builder,
    offered: Sequence[ties.Group],
    leaf_of: Mapping[int, str],
    res: ties.Fill,
    static: BoardStatic,
    facts: Mapping[str, Any],
    out: Authored,
    limit: int,
) -> _Rec:
    """Apply what the fill returned, checked: a part moves only from a block's own members to a new leaf
    under that block (``origin: fill``) or to the planner leaf below it that holds its seed, at most once;
    anything else is rejected with a warning. No leaf grows past ``limit`` parts (``split.start_parts``,
    the proposer's leaf size and the plan check's ``leaf_parts``): the ties beyond it, weakest first, form
    satellite leaves under the same block, one per rail, noted ``split from <leaf>``. Lost ties go to
    ``ties_lost`` of the cluster holding the seed that lost the part, except shared-rail decap ties (any IC
    on the rail could take the part), which are only counted. Returns the record the report is made of."""
    fps = static.footprints
    by_id = {g.id: g for g in offered}
    block_of = {r: g.id for g in offered for r in g.members}
    used: set[int] = set()
    holder: dict[int, str] = {}
    """Row -> the cluster the fill put it in."""
    taken = set(clusters)
    made: dict[str, list[str]] = {}
    rec = _Rec(offered=offered, held_out={r: (why, d) for r, why, d in res.tieset.held_out})
    kinds = facts_nets(facts)

    def member(gid: str, r: int, t: ties.Tie | None) -> dict[str, Any]:
        item: dict[str, Any] = {"id": fps[r].key, "ref": fps[r].ref}
        if t is not None:
            item.update({"tie": t.rule, "via": t.via})
        why = b.groups[gid].reasons.get(r)
        if why:
            item["reason"] = why
        return item

    for lf in res.leaves:
        g = by_id.get(lf.group)
        sats = [t.sat for t in lf.ties]
        own = set() if g is None else g.members - g.pinned
        seed_ok = g is not None and (lf.seed in g.pinned or (lf.seed in own and lf.seed not in used))
        if (
            not seed_ok
            or not sats
            or len(set(sats)) != len(sats)
            or lf.seed in sats
            or not set(sats) <= own
            or set(sats) & used
        ):
            ref = fps[lf.seed].ref if 0 <= lf.seed < len(fps) else "?"
            out.warnings.append({"code": "fill_rejected", "detail": f"{lf.group}: {ref}"})
            for r in sats:
                rec.rejected.setdefault(r, lf.seed)
            continue
        gid = lf.group
        used |= set(sats)
        # a leaf holds at most ``limit`` parts, as the proposer's leaves do: the strongest ties stay with
        # the seed, the rest form satellite leaves on the same block, one per rail (``rail_chunks``)
        ranked = sorted(lf.ties, key=lambda t: (t.rank, t.sat))
        have = len(clusters[leaf_of[lf.seed]]["members"]) if lf.seed in leaf_of else 1
        room = max(0, limit - have)
        keep, rest = sorted(ranked[:room], key=lambda t: t.sat), ranked[room:]

        def new_leaf(
            lead: int, ts: Sequence[ties.Tie], lead_tie: ties.Tie | None, note: str, gid: str = gid
        ) -> str:
            cid = _leaf_id(gid, fps[lead].ref, taken)
            made.setdefault(gid, []).append(cid)
            parent = clusters[gid]
            ms = [member(gid, lead, lead_tie), *(member(gid, t.sat, t) for t in ts)]
            clusters[cid] = {
                "id": cid,
                "label": "",
                "parent": gid,
                "kind": parent["kind"],
                "domain": parent["domain"],
                "seed": {"id": fps[lead].key, "ref": fps[lead].ref},
                "members": sorted(ms, key=lambda m: m["id"]),
                "region": None,
                "order": 0,
                "slack_mm": None,
                "status": "todo",
                "origin": "fill",
                "note": note,
            }
            holder[lead] = cid
            out.filled["leaves"] += 1
            out.filled["parts"] += 1
            return cid

        if lf.seed in leaf_of:
            to = leaf_of[lf.seed]
            leaf = clusters[to]
            added = [member(gid, t.sat, t) for t in keep]
            leaf["members"] = sorted([*leaf["members"], *added], key=lambda m: m["id"])
        else:
            used.add(lf.seed)
            to = new_leaf(lf.seed, keep, None, "")
        for t in keep:
            holder[t.sat] = to
        out.filled["parts"] += len(keep)
        rec.leaves.append(
            {
                "leaf": to,
                "block": gid,
                "seed": fps[lf.seed].ref,
                "new": lf.seed not in leaf_of,
                "add": [
                    {"ref": fps[t.sat].ref, "rule": t.rule, "via": t.via, "on": _on(static, kinds, t)}
                    for t in keep
                ],
            }
        )
        for lead, part in rail_chunks(static, kinds, rest, limit):
            lead_tie = next(t for t in part if t.sat == lead)
            others = [t for t in part if t.sat != lead]
            cid = new_leaf(lead, others, lead_tie, f"split from {to}: over the leaf limit of {limit} parts")
            for t in others:
                holder[t.sat] = cid
            out.filled["parts"] += len(others)
            rec.leaves.append(
                {
                    "leaf": cid,
                    "block": gid,
                    "seed": fps[lead].ref,
                    "new": True,
                    "split_from": to,
                    "add": [
                        {"ref": fps[t.sat].ref, "rule": t.rule, "via": t.via, "on": _on(static, kinds, t)}
                        for t in part
                    ],
                }
            )
            rec.split += len(part)
    for gid in by_id:
        c = clusters[gid]
        c["members"] = [m for m in c["members"] if static.index[m["id"]] not in used]
    for gid, cids in made.items():  # new leaves after the planner's own children, in the fill's order
        base = max((clusters[k]["order"] for k in b.groups[gid].children), default=-10) + 10
        for i, cid in enumerate(cids):
            clusters[cid]["order"] = min(base + 10 * i, 9999)
    lost = 0
    seen: set[tuple[str, int]] = set()
    for t in res.lost:
        gid = block_of.get(t.sat)
        src = holder.get(t.seed) or leaf_of.get(t.seed)
        if gid is None or src is None:
            continue
        dst = holder.get(t.sat) or leaf_of.get(t.sat) or gid
        if dst == src or (src, t.sat) in seen:
            continue
        seen.add((src, t.sat))
        if t.via == edits.SHARED_RAIL:  # a decap any IC on the rail could take: counted only
            rec.shared += 1
            continue
        c = clusters[src]
        entry = {"id": fps[t.sat].key, "ref": fps[t.sat].ref, "tie": t.rule, "via": t.via, "to": dst}
        c["ties_lost"] = [*(c.get("ties_lost") or []), entry]
        lost += 1
        why = "ambiguous" if t.rank in _ALT else "seed" if t.to is None else "precedence"
        rec.lost.append((t.sat, t.seed, t, why))
    if rec.shared:
        detail = f"{rec.shared} shared-rail decap(s) given to another IC on the rail"
        out.warnings.insert(0, {"code": "shared_rail", "detail": detail})
    if lost:
        out.warnings.insert(0, {"code": "ties_lost", "detail": f"{lost} tie(s) lost to another seed"})
    rec.lost.extend(_boundary(res.tieset, offered))
    for n in dict.fromkeys(res.notes):
        out.warnings.append({"code": "fill_note", "detail": n})
    rec.holder = holder
    return rec


GRAPH_CONF: Final = ("high", "medium")
"""Confidences of a graph dependency ``fill: graph`` follows (a ``low`` one is a guess between masters)."""
GRAPH_VIA_MAX: Final = 60


def _graph_fill(
    clusters: dict[str, dict[str, Any]],
    b: _Builder,
    leaf_of: Mapping[int, str],
    rec: _Rec,
    static: BoardStatic,
    g: ng.Graph,
    limit: int,
    out: Authored,
) -> None:
    """``fill: graph``: after the tie fill, a block's own member that no tie took (``no_tie``) and that the
    graph hangs under a master with ``GRAPH_CONF`` joins the leaf holding that master, when the leaf belongs
    to the same block (a planner leaf the tie fill was offered, or a leaf the fill formed there) and stays
    within ``limit`` parts and is not ``single``; else, for the limit, it stays on the block (``room``). Parts
    the tie fill held out or rejected on purpose, and parts a block boundary cut, are left alone. Order: high
    before medium, then by reference."""
    fps = static.footprints
    rec.graph = []
    leaf_block: dict[str, str] = {}
    for grp in rec.offered:
        for r in grp.pinned:
            if r in leaf_of:
                leaf_block[leaf_of[r]] = grp.id
    for lf in rec.leaves:
        leaf_block[lf["leaf"]] = lf["block"]
    where: dict[int, str] = {}
    for lid in leaf_block:
        for m in clusters[lid]["members"]:
            where[static.index[m["id"]]] = lid
    cut = {x for x, _, _, why in rec.lost if why == "boundary"}
    cands: list[tuple[int, tuple[Any, ...], int, str, ng.Dep]] = []
    for grp in rec.offered:
        for m in clusters[grp.id]["members"]:
            r = static.index[m["id"]]
            d = g.deps.get(r)
            if d is None or d.conf not in GRAPH_CONF or r in rec.rejected or r in rec.held_out or r in cut:
                continue
            lid = where.get(d.master)
            if lid is None or leaf_block.get(lid) != grp.id or clusters[lid].get("single"):
                continue
            cands.append((GRAPH_CONF.index(d.conf), ng.natural(fps[r].ref), r, grp.id, d))
    rows: dict[str, dict[str, Any]] = {}
    moved: dict[str, set[int]] = {}
    for _, _, r, blk, d in sorted(cands, key=lambda t: (t[0], t[1], fps[t[2]].key)):
        lid = where[d.master]
        leaf = clusters[lid]
        if len(leaf["members"]) + 1 > limit:
            rec.room[r] = (lid, fps[d.master].ref)
            continue
        item: dict[str, Any] = {
            "id": fps[r].key, "ref": fps[r].ref, "tie": "graph", "via": d.why[:GRAPH_VIA_MAX],
        }  # fmt: skip
        why = b.groups[blk].reasons.get(r)
        if why:
            item["reason"] = why
        leaf["members"] = sorted([*leaf["members"], item], key=lambda m: m["id"])
        moved.setdefault(blk, set()).add(r)
        row = rows.setdefault(lid, {"leaf": lid, "block": blk, "master": fps[d.master].ref, "add": []})
        row["add"].append({"ref": fps[r].ref, "why": d.why, "conf": d.conf})
        out.filled["parts"] += 1
        out.filled["graph"] = out.filled.get("graph", 0) + 1
    for blk, gone in moved.items():
        c = clusters[blk]
        c["members"] = [m for m in c["members"] if static.index[m["id"]] not in gone]
    rec.graph = [rows[k] for k in sorted(rows, key=lambda k: (leaf_block[k], k))]
    if rec.room:
        n = len(rec.room)
        out.warnings.append(
            {"code": "graph_room", "detail": f"{n} graph dependent(s) left on their block: the leaf is full"}
        )


def _boundary(ts: ties.TieSet, offered: Sequence[ties.Group]) -> list[tuple[int, int, ties.Tie, str]]:
    """Ties a block boundary cut: a block's own member whose strongest tie (rank, then seed) went to a part
    outside its block, so the fill could not take it there. The alternatives of a shared rail or regulator
    (any of several ICs could take the part) are not counted, nor another candidate of the same kind."""
    own = {r for g in offered for r in g.members - g.pinned}
    won = {t.sat: t for t in ts.ties}
    for t in ts.lost:
        if t.to is None:  # a seed of its own: its tie as a satellite
            won.setdefault(t.sat, t)
    out: list[tuple[int, int, ties.Tie, str]] = []
    first: set[int] = set()
    for d in ts.dropped:  # sorted by (sat, rank, seed, rule): the first per part is its strongest
        if d.sat in first or d.sat not in own or d.rank in _ALT:
            continue
        first.add(d.sat)
        w = won.get(d.sat)
        if w is not None and (w.rank, w.seed, w.rule) <= (d.rank, d.seed, d.rule):
            continue
        if w is not None and w.rule == d.rule and w.via.split(":")[0] == d.via.split(":")[0]:
            continue
        out.append((d.sat, d.seed, d, "boundary"))
    return out


def _on(static: BoardStatic, kinds: Mapping[str, str], t: ties.Tie) -> str | None:
    """The pin net or rail a tie is about: the seed's tied pads' net the part also touches, else a net both
    share; ground is never the answer (by the facts' net kinds, else by a ground-like name)."""
    fps = static.footprints
    seed, sat = fps[t.seed].pads, fps[t.sat].pads
    mine = {
        p.net
        for p in sat
        if p.net is not None and kinds.get(p.net, "ground" if _GROUND.match(p.net) else "") != "ground"
    }
    hit = sorted({seed[i].net for i in t.pads if 0 <= i < len(seed) and seed[i].net in mine})  # pyright: ignore[reportArgumentType]
    if not hit:
        hit = sorted(mine & {p.net for p in seed if p.net is not None})
    return hit[0] if hit else None


def _leaf_id(gid: str, ref: str, taken: set[str]) -> str:
    base = f"{gid}.{_ID_CHARS.sub('-', ref)}"[:44]
    cid, n = base, 2
    while cid in taken:
        cid, n = f"{base}-{n}", n + 1
    taken.add(cid)
    return cid


def _build(
    sp: Mapping[str, Any],
    b: _Builder,
    static: BoardStatic,
    params: Params,
    actor: str,
    held: frozenset[int],
    outline: rg.Box | None = None,
    origin: str = "planner",
) -> tuple[dict[str, dict[str, Any]], dict[int, str | None], Params]:
    """The clusters, the ``unassigned_ok`` rows and the params of a spec; problems go to ``b``."""
    for k in sp:
        if k not in TOP_KEYS:
            b.err(str(k), f"unknown field; fields: {', '.join(TOP_KEYS)}")
    b.regions = rg.expand(sp.get("regions"), outline, b.err)
    groups = sp.get("groups")
    if not isinstance(groups, list) or not groups:
        b.err("groups", "needs a list of groups")
        groups = []
    if groups:
        exp = mirror.expand(groups, static, b.intent, b)
        groups, b.paths, b.failed, b.mirrors = exp.groups, exp.paths, exp.failed, exp.rows
    for i, g in enumerate(groups):
        b.group(g, f"groups[{i}]", None)
    roots = [gid for gid in b.listed if b.groups[gid].parent is None]
    b.orders(roots, sp.get("order"), "order")
    for gid in b.listed:
        g = b.groups[gid]
        b.orders(g.children, g.raw.get("order"), f"{g.path}.order")
    ok_rows: dict[int, str | None] = {}
    raw_ok: Any = sp.get("unassigned_ok") or []
    if isinstance(raw_ok, Mapping):
        raw_ok = [{"ref": k, "reason": v} for k, v in raw_ok.items()]
    if not isinstance(raw_ok, list):
        b.err("unassigned_ok", "must be a list of refs (or {ref, reason})")
        raw_ok = []
    for j, u in enumerate(raw_ok):
        up = f"unassigned_ok[{j}]"
        token, reason = (
            (u.get("ref") or u.get("id"), u.get("reason")) if isinstance(u, Mapping) else (u, None)
        )
        r = b.row(up, token)
        if r is not None and b.claim(up, r):
            ok_rows[r] = reason if isinstance(reason, str) and reason else None
    try:
        merged = dict(params.to_doc())
        for k, v in (sp.get("params") or {}).items():
            merged[k] = (
                {**merged[k], **v} if isinstance(v, Mapping) and isinstance(merged.get(k), dict) else v
            )
        params = from_doc(merged)
    except (ParamError, AttributeError) as exc:
        b.err("params", getattr(exc, "message", str(exc)))
    fps = static.footprints
    clusters: dict[str, dict[str, Any]] = {}
    region_ids = {r["id"] for r in b.regions}
    raw_regions = sp.get("regions")
    named_regions = {
        r["id"]
        for r in (raw_regions if isinstance(raw_regions, list) else [])
        if isinstance(r, Mapping) and isinstance(r.get("id"), str)
    }
    for gid in b.listed:
        g = b.groups[gid]
        raw = g.raw
        kind = raw.get("kind", "block")
        if kind not in model.KINDS:
            b.err(f"{g.path}.kind", f"not a kind; kinds: {', '.join(model.KINDS)}")
        domain = raw.get("domain")
        if domain not in model.DOMAINS:
            b.err(f"{g.path}.domain", "must be analog, digital, power, mixed or null")
        seed: int | None = None
        if raw.get("seed") is not None:
            seed = b.row(f"{g.path}.seed", raw["seed"])
            if seed is not None and seed not in g.rows:
                b.err(f"{g.path}.seed", "the seed must be one of the group's members")
                seed = None
        single = raw.get("single")
        reason = raw.get("single_reason")
        if isinstance(single, Mapping):
            reason = single.get("reason", reason)
            single = bool(single.get("single", True))
        elif isinstance(single, str):
            single, reason = True, single
        if single and not (isinstance(reason, str) and reason.strip()):
            b.err(f"{g.path}.single", "single needs a reason (single_reason)")
        if single and (len(g.rows) != 1 or g.children):
            b.err(f"{g.path}.single", "single marks a leaf with exactly one member and no children")
        if single and isinstance(reason, str) and len(reason) > model.TEXT_MAX:
            b.err(f"{g.path}.single_reason", f"longer than {model.TEXT_MAX} characters")
        g.single = bool(single)
        block = raw.get("block", False)
        if not isinstance(block, bool):
            b.err(f"{g.path}.block", "must be true or false")
        elif block and (seed is not None or raw.get("leaf") or single):
            b.err(f"{g.path}.block", "a block takes no seed, leaf or single")
        g.block = block is True
        if id(raw) in b.failed:
            continue
        region = raw.get("region")
        if region is not None and (
            not isinstance(region, str) or (region not in region_ids and region not in named_regions)
        ):
            known = ", ".join(sorted(region_ids))[:200] or "none"
            b.err(f"{g.path}.region", f"no region {_q(region)} in regions; regions: {known}")
        if not raw.get("members") and not g.children:  # (members that failed are reported already)
            b.err(g.path, "a group needs members or children")
        if g.children and (seed is not None or raw.get("leaf")):
            b.err(g.path, "a group with children is not a leaf: drop seed / leaf")
        ms: dict[str, Any] = {}
        raw_ms = raw.get("member_slack", raw.get("member_slack_mm")) or {}
        if not isinstance(raw_ms, Mapping):
            b.err(f"{g.path}.member_slack", "must be a mapping of ref to mm")
            raw_ms = {}
        for tok, mm in raw_ms.items():
            r = b.row(f"{g.path}.member_slack.{tok}", tok)
            if r is not None:
                ms[fps[r].key] = mm
        if not g.children and not g.block and g.rows and seed is None:
            # an untrusted placement: a part's being locked or held where it is says nothing of its role
            seed = edits.pick_seed(static, g.rows, held if params.placement == "trusted" else frozenset())
            if edits.passive(fps[seed]):
                b.warn("passive_seed", f"{gid}: {fps[seed].ref}")
        label = _text(b, raw, "label", g.path)
        if len(label) > model.LABEL_MAX:
            b.warn("label_cut", f"{gid}: cut to {model.LABEL_MAX} characters")
            label = label[: model.LABEL_MAX]
        note = _text(b, raw, "note", g.path)
        if len(note) > model.NOTE_MAX:
            b.err(f"{g.path}.note", f"longer than {model.NOTE_MAX} characters ({len(note)})")
        c: dict[str, Any] = {
            "id": gid,
            "label": label,
            "parent": g.parent,
            "kind": kind,
            "domain": domain,
            "seed": None if seed is None else {"id": fps[seed].key, "ref": fps[seed].ref},
            "members": [
                {"id": fps[r].key, "ref": fps[r].ref, **({"reason": g.reasons[r]} if r in g.reasons else {})}
                for r in sorted(g.rows, key=lambda r: fps[r].key)
            ],
            "region": raw.get("region"),
            "order": g.order,
            "slack_mm": raw.get("slack_mm"),
            "status": "todo",
            "origin": origin,
            "edited_by": actor[: model.ACTOR_MAX],
            "note": note,
        }
        if ms:
            c["member_slack_mm"] = ms
        if single:
            c["single"] = True
            c["single_reason"] = str(reason)
        pattern, channel = raw.get("pattern"), raw.get("channel")
        if (pattern is None) != (channel is None):
            missing = "channel" if channel is None else "pattern"
            b.err(f"{g.path}.{missing}", "pattern and channel go together: give both or neither")
        elif pattern is not None:
            c["pattern"], c["channel"] = str(pattern), str(channel)
        clusters[gid] = c
    return clusters, ok_rows, params


def _text(b: _Builder, raw: Mapping[str, Any], key: str, path: str) -> str:
    v = raw.get(key)
    if v is None:
        return ""
    if not isinstance(v, str):
        b.err(f"{path}.{key}", "must be text")
        return ""
    return v


def _seed_blocks(
    clusters: dict[str, dict[str, Any]], b: _Builder, static: BoardStatic, held: frozenset[int]
) -> None:
    """A ``block: true`` group the fill gave no child ends as a leaf: seed it now."""
    parents = {c["parent"] for c in clusters.values()}
    for gid in b.listed:
        c = clusters.get(gid)
        if c is None or not b.groups[gid].block or gid in parents or not c["members"]:
            continue
        left = {m["id"] for m in c["members"]}
        rows = [r for r in b.groups[gid].rows if static.footprints[r].key in left]
        fp = static.footprints[edits.pick_seed(static, rows, held)]
        c["seed"] = {"id": fp.key, "ref": fp.ref}


def author(
    spec: Any,
    static: BoardStatic,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any],
    params: Params,
    *,
    board_file: str,
    actor: str,
    at: str | None = None,
    fill: bool | str = True,
    fill_fn: FillFn | None = None,
    held: frozenset[int] = frozenset(),
    outline: rg.Box | None = None,
    graph: ng.Graph | None = None,
    origin: str = "planner",
) -> Authored:
    """Build the plan document from a planner's spec (see the module text). ``fill``: ``True`` (the tie
    fill), ``"graph"`` (the tie fill, then the graph dependents) or ``False``. ``outline``: the board
    outline's bounding box in KiCad board nm, for the region forms. ``graph``: the netlist graph when the
    caller has it (built here for ``fill: graph`` otherwise). Raises ``SpecError`` with every problem found;
    nothing is half built. ``origin``: the origin written on the spec's groups."""
    sp = parse(spec)
    b = _Builder(static, intent)
    try:
        clusters, ok_rows, params = _build(sp, b, static, params, actor, held, outline, origin)
    except _Full:
        raise SpecError(b.errors, stopped=True) from None
    except RecursionError:
        raise SpecError([*b.errors, _e("plan", "invalid_plan", "nested too deep")]) from None
    if b.errors:
        raise SpecError(b.errors)
    fps = static.footprints
    out = Authored({}, [], len(ok_rows), warnings=list(b.warnings))
    rec: _Rec | None = None
    if fill:
        rec = _Rec(graph=[] if fill == "graph" else None)
        offered, leaf_of = _fill_groups(b)
        if offered:
            res = (fill_fn or ties.fill_leaves)(static, facts, intent, params, offered)
            rec = _apply_fill(
                clusters, b, offered, leaf_of, res, static, facts, out, params.split_start_parts
            )
            if fill == "graph":
                g = graph or ng.build_graph(static, facts, intent, params)
                _graph_fill(clusters, b, leaf_of, rec, static, g, params.split_start_parts, out)
    _seed_blocks(clusters, b, static, held if params.placement == "trusted" else frozenset())
    doc: dict[str, Any] = {
        "schema": model.SCHEMA,
        "board": {"file": board_file, "static_hash": str(facts.get("static_hash") or static_hash(static))},
        "intent_hash": intent_hash(intent),
        "params": params.to_doc(),
        "clusters": list(clusters.values()),
        "regions": b.regions,
        "review": {"state": "none", "by": None, "at": None, "plan_hash": None},
        "changed": {"by": actor, "at": at, "tool": "propose_assembly"},
    }
    if ok_rows:
        doc["unassigned_ok"] = [
            {"id": fps[r].key, "ref": fps[r].ref, **({"reason": why[: model.TEXT_MAX]} if why else {})}
            for r, why in ok_rows.items()
        ]
    try:
        out.doc = model.normalize(doc, static)
    except model.PlanError as exc:
        raise SpecError([_e(exc.path, exc.code, exc.message)]) from exc
    named = {static.index[m["id"]] for c in out.doc["clusters"] for m in c["members"]}
    out.unassigned = sorted(
        (fps[r].ref for r in range(len(fps)) if r not in named and r not in ok_rows), key=_natural
    )
    out.report = _report(out, rec, b, static)
    out.warnings = summary(out.warnings)
    return out


def fill_mode(v: Any) -> bool | str:
    """The ``fill`` argument: ``"graph"`` (the tie fill, then the graph dependents), else true or false."""
    return "graph" if v == "graph" else bool(v)


def summary(warnings: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One warning per code, in the order the codes first appear: ``{code, count, detail}`` with the
    first detail, uncut (the report lists every one)."""
    seen: dict[str, list[str]] = {}
    for w in warnings:
        seen.setdefault(str(w["code"]), []).append(str(w["detail"]))
    return [{"code": code, "count": len(ds), "detail": ds[0]} for code, ds in seen.items()]


LOOSE_WHY: Final = ("rejected", "boundary", "bulk", "ambiguous", "room", "no_tie")
"""Why the fill left a block's own member on the block, in the order they are tested."""


def _report(out: Authored, rec: _Rec | None, b: _Builder, static: BoardStatic) -> dict[str, Any]:
    """The fill, part by part, as the written plan has it (every row is read back from ``out.doc``)::

    summary   counts: parts, leaves, new_leaves, lost {why: n}, shared_rail, split, loose {why: n}, ...
    warnings  every warning, uncut, in order
    lost      {ref, block, master, rule, via, why, in, master_in}: a tie the part did not follow;
              why: boundary (the master is outside the part's block), ambiguous (a regulator rail
              several regulators share, dealt by sheet and annotation order), precedence (a stronger
              tie won), seed (the part is a seed of its own)
    loose     {block, parts [{ref, why, detail?}]}: own members the fill left on the block; why is
              one of LOOSE_WHY (``room``: a graph dependent whose leaf is at the part limit)
    leaves    {leaf, block, seed, new, split_from?, add [{ref, rule, via, on}]}: what the fill added
              (``on``: the pin net or rail); ``split_from``: a satellite leaf of parts tied to that leaf's
              seed that the leaf limit kept out of it (``split`` counts those parts)
    graph     {leaf, block, master, add [{ref, why, conf}]}: what ``fill: graph`` added, with the graph's
              reason and confidence
    mirrors   {mirror, of, by, pairs, skipped}
    """
    fps = static.footprints
    where = {m["id"]: c["id"] for c in out.doc["clusters"] for m in c["members"]}

    def at(r: int) -> str:
        return where.get(fps[r].key, "unassigned")

    rep: dict[str, Any] = {"warnings": [dict(w) for w in out.warnings]}
    count: dict[str, Any] = {"fill": rec is not None and ("graph" if rec.graph is not None else True)}
    if rec is not None:
        block_of = {r: g.id for g in rec.offered for r in g.members}
        lost = [
            {
                "ref": fps[x].ref, "block": block_of.get(x, at(x)), "master": fps[m].ref, "rule": t.rule,
                "via": t.via, "why": why, "in": at(x), "master_in": at(m),
            }
            for x, m, t, why in rec.lost
        ]  # fmt: skip
        lost.sort(key=lambda d: (_natural(d["ref"]), _natural(d["master"]), d["why"]))
        cut = {x: m for x, m, _, why in rec.lost if why == "boundary"}
        loose: list[dict[str, Any]] = []
        by_id = {c["id"]: c for c in out.doc["clusters"]}
        for g in rec.offered:
            c = by_id[g.id]
            parts: list[dict[str, Any]] = []
            for item in c["members"]:
                r = static.index[item["id"]]
                if r in rec.rejected:
                    row = {"why": "rejected", "detail": f"the leaf of {fps[rec.rejected[r]].ref}"}
                elif r in cut:
                    row = {"why": "boundary", "detail": f"{fps[cut[r]].ref} in {at(cut[r])}"}
                elif r in rec.held_out:
                    why, detail = rec.held_out[r]
                    row = {"why": why, "detail": detail}
                elif r in rec.room:
                    lid, master = rec.room[r]
                    row = {"why": "room", "detail": f"{master} in {lid}"}
                else:
                    row = {"why": "no_tie"}
                parts.append({"ref": fps[r].ref, **row})
            if parts:
                parts.sort(key=lambda d: (LOOSE_WHY.index(d["why"]), _natural(d["ref"])))
                loose.append({"block": g.id, "parts": parts})
        rep.update({"lost": lost, "loose": loose, "leaves": rec.leaves})
        if rec.graph is not None:
            rep["graph"] = rec.graph
        count.update(
            {
                "parts": out.filled["parts"],
                "leaves": len(rec.leaves),
                "new_leaves": out.filled["leaves"],
                "lost": _counts(d["why"] for d in lost),
                "shared_rail": rec.shared,
                "split": rec.split,
                "loose": _counts(p["why"] for blk in loose for p in blk["parts"]),
            }
        )
        if rec.graph is not None:
            count["graph"] = {"added": sum(len(x["add"]) for x in rec.graph), "room": len(rec.room)}
    rep["mirrors"] = b.mirrors
    count.update(
        {"mirrors": len(b.mirrors), "warnings": len(out.warnings), "unassigned": len(out.unassigned)}
    )
    return {"summary": count, **rep}


def _counts(whys: Any) -> dict[str, int]:
    n: dict[str, int] = {}
    for w in whys:
        n[w] = n.get(w, 0) + 1
    return dict(sorted(n.items()))


def _natural(ref: str) -> tuple[str, int, str]:
    m = re.match(r"^([A-Za-z_]*)(\d*)(.*)$", ref)
    assert m is not None
    return (m.group(1), int(m.group(2)) if m.group(2) else -1, m.group(3))
