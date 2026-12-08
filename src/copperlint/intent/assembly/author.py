# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
"""A plan the planner authors in one call (``propose_assembly {start: "planner", plan}``). Pure.

The planner reads the documentation, datasheets and schematic and writes the whole grouping; the code checks
it as a whole (every problem at once), resolves members (a symbol path, or a reference designator), and,
with ``fill``, lets the automation place the small parts the planner left on a block (``ties.fill_leaves``:
decaps, regulator and dedicated-pin parts tied to their IC). A group with children is a block; a group
without children is a leaf, built around ``seed`` or else its first member. The fill takes only a block's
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
            seed: U1604          # optional; default: the first member
            members: [U1604, C1604, {ref: C1622, reason: AVDD12 output cap}]
            member_slack: {C1604: 2.0}
          - {id: edge, single: true, single_reason: card-edge anchor, members: [U1801]}
    unassigned_ok: [J5, {ref: MH1, reason: mounting hole}]   # parts meant to stay loose
    params: {...}                # optional, as the params op
    regions: [...]               # optional, as set_region
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import yaml

from copperlint.core.model import BoardStatic, intent_hash, static_hash
from copperlint.intent.assembly import model, ties
from copperlint.intent.assembly.params import ParamError, Params, from_doc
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
    "single",
    "single_reason",
)
MAX_ERRORS: Final = 50
_ID_CHARS: Final = re.compile(r"[^A-Za-z0-9_.:-]")

FillFn = Callable[
    [BoardStatic, Mapping[str, Any], Mapping[str, Any], Params, Sequence[ties.Group]], ties.Fill
]
"""The fill: ``ties.fill_leaves`` (tests pass a stand-in)."""


class SpecError(Exception):
    """The spec has problems; ``errors`` lists every one found (``{path, code, message}``), at most
    ``MAX_ERRORS``."""

    def __init__(self, errors: list[dict[str, str]]) -> None:
        super().__init__(f"{len(errors)} problem(s) in the plan spec")
        self.errors = errors[:MAX_ERRORS]


@dataclass
class Authored:
    doc: dict[str, Any]
    unassigned: list[str]
    """Refs of the parts no group names and ``unassigned_ok`` does not list, sorted."""
    accepted: int
    """Parts left loose on purpose (``unassigned_ok``)."""
    filled: dict[str, int] = field(default_factory=lambda: {"leaves": 0, "parts": 0})
    preview: list[dict[str, Any]] = field(default_factory=lambda: [])
    """Where the fill put each own member of a group it was offered (``to``: a leaf id, or the group itself
    when the part stays loose there) and why (tie, via, reason)."""
    warnings: list[dict[str, str]] = field(default_factory=lambda: [])


def parse(spec: Any) -> Mapping[str, Any]:
    """The spec object from YAML / JSON text or an object."""
    if isinstance(spec, str):
        if len(spec) > SPEC_TEXT_MAX:
            raise SpecError([_e("plan", "invalid_plan", f"longer than {SPEC_TEXT_MAX} characters")])
        try:
            spec = yaml.safe_load(spec)
        except yaml.YAMLError as exc:
            raise SpecError([_e("plan", "invalid_plan", f"not YAML or JSON: {exc}")]) from exc
    if not isinstance(spec, Mapping):
        raise SpecError([_e("plan", "invalid_plan", "the plan spec must be a mapping with groups")])
    return spec


def _e(path: str, code: str, message: str) -> dict[str, str]:
    return {"path": path, "code": code, "message": message}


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


class _Builder:
    def __init__(self, static: BoardStatic, intent: Mapping[str, Any]) -> None:
        self.static = static
        self.intent = intent
        self.errors: list[dict[str, str]] = []
        self.groups: dict[str, _G] = {}
        self.listed: list[str] = []
        self.where: dict[int, str] = {}
        """Row to the path that names it (duplicates are errors)."""

    def err(self, path: str, message: str, code: str = "invalid_plan") -> None:
        self.errors.append(_e(path, code, message))

    def row(self, path: str, token: Any) -> int | None:
        if not isinstance(token, str) or not token:
            self.err(path, f"not a reference or symbol path: {token!r}", "unknown_component")
            return None
        res = resolve(self.static, self.intent, token)
        if res.row is None:
            code = "ambiguous_ref" if res.note and "shared by" in res.note else "unknown_component"
            self.err(path, res.note or f"no component {token}", code)
        return res.row

    def claim(self, path: str, row: int) -> bool:
        if row in self.where:
            self.err(path, f"{self.static.footprints[row].ref} is also at {self.where[row]}")
            return False
        self.where[row] = path
        return True

    def group(self, raw: Any, path: str, parent: str | None) -> None:
        if not isinstance(raw, Mapping):
            self.err(path, "a group must be a mapping")
            return
        for k in raw:
            if k not in GROUP_KEYS:
                self.err(f"{path}.{k}", f"unknown field; fields: {', '.join(GROUP_KEYS)}")
        gid = raw.get("id")
        if not isinstance(gid, str) or not model.ID_RE.match(gid):
            self.err(f"{path}.id", f"needs an id like blk-power (letters, digits, _.:-): {gid!r}")
            return
        if gid in self.groups:
            self.err(f"{path}.id", f"duplicate group id (also {self.groups[gid].path})")
            return
        g = _G(path, gid, parent, raw)
        self.groups[gid] = g
        self.listed.append(gid)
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
            self.group(k, f"{path}.children[{j}]", gid)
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
                    if x not in ids:
                        self.err(f"{path}[{j}]", f"{x!r} is not a group at this level")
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
        if g.children:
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
        if g.children and g.rows:
            pins = frozenset(pinned.get(gid, ()))
            out.append(ties.Group(gid, frozenset(g.rows) | pins, pins))
    return out, leaf_of


def _apply_fill(
    clusters: dict[str, dict[str, Any]],
    b: _Builder,
    offered: Sequence[ties.Group],
    leaf_of: Mapping[int, str],
    res: ties.Fill,
    static: BoardStatic,
    out: Authored,
) -> None:
    """Apply what the fill returned, checked: a part moves only from a block's own members to a new leaf
    under that block (``origin: fill``) or to the planner leaf below it that holds its seed, at most once;
    anything else is rejected with a warning. Lost ties go to ``ties_lost`` of the cluster holding the seed
    that lost the part, except shared-rail decap ties (any IC on the rail could take the part), which are
    only counted in a note and listed in the preview. ``out.preview`` says where each part went and why."""
    fps = static.footprints
    by_id = {g.id: g for g in offered}
    block_of = {r: g.id for g in offered for r in g.members}
    used: set[int] = set()
    holder: dict[int, str] = {}
    """Row -> the cluster the fill put it in."""
    taken = set(clusters)
    made: dict[str, list[str]] = {}

    def member(gid: str, r: int, t: ties.Tie | None) -> dict[str, Any]:
        item: dict[str, Any] = {"id": fps[r].key, "ref": fps[r].ref}
        if t is not None:
            item.update({"tie": t.rule, "via": t.via})
        why = b.groups[gid].reasons.get(r)
        if why:
            item["reason"] = why
        return item

    def line(gid: str, r: int, to: str, seed: int, t: ties.Tie | None) -> None:
        why = "" if t is None else f"{t.rule}, {t.via}"
        out.preview.append({"ref": fps[r].ref, "group": gid, "to": to, "seed": fps[seed].ref, "why": why})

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
            out.warnings.append({"code": "fill_rejected", "detail": f"{lf.group}: {ref}"[:80]})
            continue
        gid = lf.group
        used |= set(sats)
        if lf.seed in leaf_of:
            to = leaf_of[lf.seed]
            leaf = clusters[to]
            added = [member(gid, t.sat, t) for t in lf.ties]
            leaf["members"] = sorted([*leaf["members"], *added], key=lambda m: m["id"])
        else:
            used.add(lf.seed)
            to = _leaf_id(gid, fps[lf.seed].ref, taken)
            made.setdefault(gid, []).append(to)
            parent = clusters[gid]
            ms = [member(gid, lf.seed, None), *(member(gid, t.sat, t) for t in lf.ties)]
            clusters[to] = {
                "id": to,
                "label": "",
                "parent": gid,
                "kind": parent["kind"],
                "domain": parent["domain"],
                "seed": {"id": fps[lf.seed].key, "ref": fps[lf.seed].ref},
                "members": sorted(ms, key=lambda m: m["id"]),
                "region": None,
                "order": 0,
                "slack_mm": None,
                "status": "todo",
                "origin": "fill",
                "note": "",
            }
            holder[lf.seed] = to
            line(gid, lf.seed, to, lf.seed, None)
            out.filled["leaves"] += 1
            out.filled["parts"] += 1
        for t in lf.ties:
            holder[t.sat] = to
            line(gid, t.sat, to, lf.seed, t)
        out.filled["parts"] += len(lf.ties)
    for gid in by_id:
        c = clusters[gid]
        c["members"] = [m for m in c["members"] if static.index[m["id"]] not in used]
    for gid, cids in made.items():  # new leaves after the planner's own children, in the fill's order
        base = max((clusters[k]["order"] for k in b.groups[gid].children), default=-10) + 10
        for i, cid in enumerate(cids):
            clusters[cid]["order"] = min(base + 10 * i, 9999)
    for g in offered:
        for r in sorted(g.members - g.pinned - used, key=lambda r: fps[r].key):
            out.preview.append({"ref": fps[r].ref, "group": g.id, "to": g.id, "seed": None, "why": "stays"})
    lost = shared = 0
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
        if t.via == "shared_rail":  # a decap any IC on the rail could take: a note and a preview line only
            shared += 1
        else:
            c = clusters[src]
            entry = {"id": fps[t.sat].key, "ref": fps[t.sat].ref, "tie": t.rule, "via": t.via, "to": dst}
            c["ties_lost"] = [*(c.get("ties_lost") or []), entry]
            lost += 1
        out.preview.append(
            {"ref": fps[t.sat].ref, "group": gid, "to": dst, "seed": fps[t.seed].ref,
             "why": f"{t.rule}, {t.via}", "lost": True}
        )  # fmt: skip
    if shared:
        detail = f"{shared} shared-rail decap tie(s) went to another IC on the rail"
        out.warnings.insert(0, {"code": "fill_note", "detail": detail})
    if lost:
        out.warnings.insert(0, {"code": "ties_lost", "detail": f"{lost} tie(s) lost to another seed"})
    for n in dict.fromkeys(res.notes):
        out.warnings.append({"code": "fill_note", "detail": n[:80]})


def _leaf_id(gid: str, ref: str, taken: set[str]) -> str:
    base = f"{gid}.{_ID_CHARS.sub('-', ref)}"[:44]
    cid, n = base, 2
    while cid in taken:
        cid, n = f"{base}-{n}", n + 1
    taken.add(cid)
    return cid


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
    fill: bool = True,
    fill_fn: FillFn | None = None,
) -> Authored:
    """Build the plan document from a planner's spec (see the module text). Raises ``SpecError`` with every
    problem found; nothing is half built."""
    sp = parse(spec)
    b = _Builder(static, intent)
    for k in sp:
        if k not in TOP_KEYS:
            b.err(str(k), f"unknown field; fields: {', '.join(TOP_KEYS)}")
    groups = sp.get("groups")
    if not isinstance(groups, list) or not groups:
        b.err("groups", "needs a list of groups")
        groups = []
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
    out = Authored({}, [], len(ok_rows))
    clusters: dict[str, dict[str, Any]] = {}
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
        if not g.children and g.rows and seed is None:
            seed = g.rows[0]  # a leaf is built around its first member unless it names a seed
        c: dict[str, Any] = {
            "id": gid,
            "label": str(raw.get("label") or "")[:60],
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
            "origin": "planner",
            "edited_by": actor[: model.ACTOR_MAX],
            "note": str(raw.get("note") or ""),
        }
        if ms:
            c["member_slack_mm"] = ms
        if single:
            c["single"] = True
            c["single_reason"] = str(reason)
        clusters[gid] = c
    if b.errors:
        raise SpecError(b.errors)
    if fill:
        offered, leaf_of = _fill_groups(b)
        if offered:
            res = (fill_fn or ties.fill_leaves)(static, facts, intent, params, offered)
            _apply_fill(clusters, b, offered, leaf_of, res, static, out)
    doc: dict[str, Any] = {
        "schema": model.SCHEMA,
        "board": {"file": board_file, "static_hash": str(facts.get("static_hash") or static_hash(static))},
        "intent_hash": intent_hash(intent),
        "params": params.to_doc(),
        "clusters": list(clusters.values()),
        "regions": sp.get("regions") or [],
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
    return out


def _natural(ref: str) -> tuple[str, int, str]:
    m = re.match(r"^([A-Za-z_]*)(\d*)(.*)$", ref)
    assert m is not None
    return (m.group(1), int(m.group(2)) if m.group(2) else -1, m.group(3))
