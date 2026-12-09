# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""Plan edits (``propose_assembly`` ops) on the plan document. Pure: a document goes in, a new document and
one result per op come out; nothing is written here.

A batch is one sequence: each op sees what the ops before it made (a block added by op 0 can take children
in op 1), and the plan has to be valid only after the last op. At the end of the batch a cluster that an
op emptied (no members, no children) dissolves, a ``single`` mark that no longer fits is dropped, and the
whole plan is validated once; a problem found there is reported on the last op that touched the cluster or
region it names.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from copperlint.core.model import BoardStatic
from copperlint.intent.assembly import model
from copperlint.intent.assembly.params import ParamError, from_doc
from copperlint.rules.tokens import resolve

OPS: Final = (
    "set",
    "add",
    "remove",
    "move_members",
    "merge_into",
    "set_parent",
    "set_region",
    "remove_region",
    "reset",
    "params",
    "review",
)
SET_FIELDS: Final = (
    "kind",
    "domain",
    "region",
    "order",
    "slack_mm",
    "member_slack_mm",
    "seed",
    "label",
    "note",
    "single",
    "single_reason",
)
MAX_OPS: Final = 200
"""Ops in one call, dry run or not: a long edit is checked and written as one sequence (no draft state on
the server). The result stays inside the MCP size budget because ``results`` of plain ops are short."""
MEMBERS_TO: Final = ("parent", "loose")
LABEL_MAX: Final = model.LABEL_MAX
SHARED_RAIL: Final = "shared_rail"
"""A decap tied by a shared rail could serve any IC on the rail: moving it is no lost tie (also in the
planner's fill)."""
DIFF_FIELDS: Final = (
    "parent",
    "kind",
    "domain",
    "seed",
    "members",
    "region",
    "order",
    "slack_mm",
    "member_slack_mm",
    "label",
    "note",
    "single",
    "status",
    "origin",
)
_EDIT_VIEW: Final = (
    "parent",
    "kind",
    "domain",
    "region",
    "order",
    "slack_mm",
    "member_slack_mm",
    "label",
    "note",
    "single",
    "single_reason",
)
_PATH_RE: Final = re.compile(r"^(clusters|regions)\[(\d+)\](?:\.(\w+))?")


class EditError(Exception):
    """One op failed; ``code`` is the contract's error code. ``subjects``: the cluster and region ids the
    problem is about (used to name the op at the end of a batch)."""

    def __init__(self, code: str, message: str, subjects: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.subjects = set(subjects)


@dataclass
class _Op:
    """What one op touched (cluster and region ids) and what it reports beside ``ok``."""

    touched: set[str] = field(default_factory=lambda: set())
    extra: dict[str, Any] = field(default_factory=lambda: {})


@dataclass
class _Batch:
    static: BoardStatic
    intent: Mapping[str, Any]
    actor: str
    added: set[str] = field(default_factory=lambda: set())
    """Clusters made by this batch: one left empty is an error, not dissolved."""
    moved: set[str] = field(default_factory=lambda: set())
    """Parts an op moved: a per-member slack that no longer covers one of them is dropped at the end."""


def origin_of(actor: str) -> str:
    """Cluster origin for an actor name: ``person`` (window, CLI user), ``proposer`` (the code) or
    ``planner`` (an MCP client or chat)."""
    if actor == "proposer":
        return "proposer"
    if actor in ("person", "window", "user") or actor.startswith(("person:", "window:", "human:")):
        return "person"
    return "planner"


def _clusters(d: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in d["clusters"]}


def _cluster(d: dict[str, Any], cid: Any) -> dict[str, Any]:
    c = _clusters(d).get(cid) if isinstance(cid, str) else None
    if c is None:
        raise EditError("unknown_cluster", f"no cluster {cid}")
    return c


def _key(static: BoardStatic, intent: Mapping[str, Any], token: Any) -> str:
    if not isinstance(token, str):
        raise EditError("unknown_component", f"not a component: {token!r}")
    res = resolve(static, intent, token)
    if res.row is None:
        code = "ambiguous_ref" if res.note and "shared by" in res.note else "unknown_component"
        raise EditError(code, res.note or f"no component {token}")
    return static.footprints[res.row].key


def _ref(static: BoardStatic, key: str) -> str | None:
    row = static.index.get(key)
    return None if row is None else static.footprints[row].ref


def _text(value: Any, what: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise EditError("invalid_plan", f"{what} must be a text of at most {limit} characters")
    return value


def _reason(op: Mapping[str, Any]) -> str | None:
    r = op.get("reason")
    return None if r is None else _text(r, "reason", model.TEXT_MAX)


def _member(static: BoardStatic, key: str, reason: str | None) -> dict[str, Any]:
    m: dict[str, Any] = {"id": key, "ref": _ref(static, key)}
    if reason:
        m["reason"] = reason
    return m


def _holder(d: dict[str, Any], key: str) -> dict[str, Any] | None:
    return next((c for c in d["clusters"] if any(m["id"] == key for m in c["members"])), None)


def _children(d: dict[str, Any], cid: str) -> list[dict[str, Any]]:
    return [c for c in d["clusters"] if c.get("parent") == cid]


def _region_in_effect(d: dict[str, Any], cid: str | None) -> str | None:
    """The region that holds cluster ``cid``: its own, else the nearest ancestor's (``model``)."""
    by = _clusters(d)
    seen: set[str] = set()
    cur = by.get(cid) if cid is not None else None
    while cur is not None and cur["id"] not in seen:
        if cur.get("region") is not None:
            return str(cur["region"])
        seen.add(cur["id"])
        parent = cur.get("parent")
        cur = by.get(parent) if parent is not None else None
    return None


def _keep_region(d: dict[str, Any], kids: Sequence[dict[str, Any]], region: str | None, o: _Op) -> None:
    """``kids`` leave a cluster whose region ``region`` held them: write it into those that would lose it
    under their new parent, so removing or merging a group never frees its child groups from its region.
    The group's own members are not kept here: a merge gives them the target's region (``_merge`` reports
    them as ``region_lost``), a remove leaves them loose."""
    if region is None:
        return
    kept = [x["id"] for x in kids if x.get("region") is None and _region_in_effect(d, x["id"]) != region]
    for x in kids:
        if x["id"] in kept:
            x["region"] = region
    if kept:
        o.touched |= set(kept)
        o.extra["region_kept"] = sorted(kept)


def _subtree(d: dict[str, Any], cid: str) -> set[str]:
    out = {cid}
    grew = True
    while grew:
        more = {c["id"] for c in d["clusters"] if c.get("parent") in out} - out
        grew = bool(more)
        out |= more
    return out


def _drop_body(d: dict[str, Any], cid: str) -> None:
    bodies = (d.get("progress") or {}).get("bodies")
    if isinstance(bodies, dict):
        bodies.pop(cid, None)


def _merge_slack(into: dict[str, Any], slack: Mapping[str, Any] | None) -> None:
    if not slack:
        return
    ms = dict(into.get("member_slack_mm") or {})
    for k, v in slack.items():
        ms.setdefault(k, v)
    into["member_slack_mm"] = ms


def _lose_tie(src: dict[str, Any], m: Mapping[str, Any], to: str | None) -> None:
    """Record on ``src`` that ``m``, tied to its seed by the proposer, was moved to ``to``."""
    lost = [t for t in src.get("ties_lost") or [] if t["id"] != m["id"]]
    entry = {"id": m["id"], "ref": m.get("ref"), "tie": m.get("tie"), "via": m.get("via"), "to": to}
    lost.append({k: v for k, v in entry.items() if v is not None})
    src["ties_lost"] = lost


def _forget_lost(c: dict[str, Any], key: str) -> None:
    if c.get("ties_lost"):
        c["ties_lost"] = [t for t in c["ties_lost"] if t["id"] != key]


def _reparent(d: dict[str, Any], cid: str, parent: Any) -> None:
    c = _cluster(d, cid)
    if parent is not None:
        _cluster(d, parent)
        if parent in _subtree(d, cid):
            raise EditError("invalid_plan", f"{parent} is {cid} or below it: parent cycle", [cid])
    c["parent"] = parent


# --------------------------------------------------------------------------- ops


def _set(d: dict[str, Any], op: Mapping[str, Any], b: _Batch, o: _Op) -> None:
    c = _cluster(d, op.get("cluster"))
    o.touched.add(c["id"])
    fields = op.get("fields")
    if not isinstance(fields, Mapping) or not fields:
        raise EditError("invalid_plan", "set needs fields")
    for name, value in fields.items():
        if name not in SET_FIELDS:
            raise EditError("invalid_plan", f"cannot set {name}; fields: {', '.join(SET_FIELDS)}")
        if name == "seed":
            if value is None:
                c["seed"] = None
                continue
            key = _key(b.static, b.intent, value)
            if key not in {m["id"] for m in c["members"]}:
                raise EditError("invalid_plan", "seed must be an own member")
            c["seed"] = {"id": key, "ref": _ref(b.static, key)}
        elif name == "member_slack_mm":
            if not isinstance(value, Mapping):
                raise EditError("invalid_plan", "member_slack_mm must be an object")
            ms = dict(c.get("member_slack_mm") or {})
            for tok, mm in value.items():
                key = _key(b.static, b.intent, tok)
                if mm is None:
                    ms.pop(key, None)
                else:
                    ms[key] = mm
            if ms:
                c["member_slack_mm"] = ms
            else:
                c.pop("member_slack_mm", None)
        elif name == "single":
            if not isinstance(value, bool):
                raise EditError("invalid_plan", "single must be true or false")
            if value:
                c["single"] = True
            else:
                c.pop("single", None)
                c.pop("single_reason", None)
        elif name == "single_reason":
            c["single_reason"] = _text(value, "single_reason", model.TEXT_MAX)
        elif name == "label":
            c["label"] = _text(value, "label", LABEL_MAX)
        elif name == "note":
            c["note"] = _text(value, "note", model.NOTE_MAX)
        else:
            if name == "region" and value is not None:
                o.touched.add(str(value))
            c[name] = value
    if c.get("single") and not str(c.get("single_reason") or "").strip():
        raise EditError("invalid_plan", "single needs single_reason: why this one-part leaf is deliberate")


def _add(d: dict[str, Any], op: Mapping[str, Any], b: _Batch, o: _Op) -> None:
    cid = op.get("id")
    if not isinstance(cid, str) or not model.ID_RE.match(cid):
        raise EditError("invalid_plan", f"add needs an id like blk-power (letters, digits, _.:-): {cid!r}")
    if cid in _clusters(d):
        raise EditError("invalid_plan", f"cluster {cid} exists")
    o.touched.add(cid)
    reason = _reason(op)
    keys = [_key(b.static, b.intent, t) for t in op.get("members") or []]
    for k in keys:
        holder = _holder(d, k)
        if holder is not None:
            raise EditError(
                "invalid_plan",
                f"{_ref(b.static, k) or k} is already a member of {holder['id']}; use move_members",
            )
    seed = op.get("seed")
    seed_key = _key(b.static, b.intent, seed) if seed is not None else None
    if seed_key is not None and seed_key not in keys:
        raise EditError("invalid_plan", "seed must be one of the members")
    parent = op.get("parent")
    if parent is not None:
        _cluster(d, parent)
        o.touched.add(parent)
    sibs = [c.get("order", 0) for c in d["clusters"] if c.get("parent") == parent]
    order = op.get("order", min(max(sibs, default=-10) + 10, 9999))
    d["clusters"].append(
        {
            "id": cid,
            "label": "",
            "parent": parent,
            "kind": op.get("kind"),
            "domain": None,
            "seed": None if seed_key is None else {"id": seed_key, "ref": _ref(b.static, seed_key)},
            "members": [_member(b.static, k, reason) for k in sorted(set(keys))],
            "region": None,
            "order": order,
            "slack_mm": None,
            "status": "todo",
            "origin": origin_of(b.actor),
            "note": "",
        }
    )
    b.added.add(cid)
    for child in op.get("children") or []:
        old = _cluster(d, child).get("parent")
        _reparent(d, child, cid)
        o.touched |= {child, *([old] if old else [])}


def _remove(d: dict[str, Any], op: Mapping[str, Any], b: _Batch, o: _Op) -> None:
    c = _cluster(d, op.get("cluster"))
    to = op.get("members_to", "parent")
    if to not in MEMBERS_TO:
        raise EditError("invalid_plan", "members_to must be parent or loose")
    parent_id = c.get("parent")
    o.touched |= {c["id"], *([parent_id] if parent_id else [])}
    region = _region_in_effect(d, c["id"])
    d["clusters"] = [x for x in d["clusters"] if x is not c]
    kids: list[dict[str, Any]] = []
    for x in d["clusters"]:
        if x.get("parent") == c["id"]:
            x["parent"] = parent_id
            o.touched.add(x["id"])
            kids.append(x)
    _keep_region(d, kids, region, o)
    parent = _clusters(d).get(parent_id) if to == "parent" and parent_id is not None else None
    if parent is not None:
        parent["members"].extend(c["members"])  # tie and via stay: the seed comes along
        _merge_slack(parent, c.get("member_slack_mm"))
        if parent.get("seed") is None and not _children(d, parent["id"]):  # as merge_into: a leaf now
            parent["seed"] = c.get("seed")
    b.moved |= {m["id"] for m in c["members"]}
    _drop_body(d, c["id"])
    o.extra["members_to"] = None if parent is None else parent["id"]


def _move(d: dict[str, Any], op: Mapping[str, Any], b: _Batch, o: _Op) -> None:
    keys = [_key(b.static, b.intent, t) for t in op.get("members") or []]
    if not keys:
        raise EditError("invalid_plan", "move_members needs members")
    reason = _reason(op)
    to = op.get("to")
    target = _cluster(d, to) if to is not None else None
    if target is not None:
        o.touched.add(target["id"])
    moving = set(keys)
    seeds = {c["id"]: (c.get("seed") or {}).get("id") for c in d["clusters"]}  # before this op
    unseeded: set[str] = set()
    for k in dict.fromkeys(keys):
        src = _holder(d, k)
        if src is not None and target is not None and src is target:
            continue  # already there
        if src is not None:
            o.touched.add(src["id"])
            m = next(m for m in src["members"] if m["id"] == k)
            src["members"] = [x for x in src["members"] if x["id"] != k]
            seed_id = seeds[src["id"]]
            if seed_id == k:
                src["seed"] = None
                unseeded.add(src["id"])
            seed_along = seed_id in moving and target is not None and seed_id != k
            if m.get("tie") and not seed_along and m.get("via") != SHARED_RAIL:
                _lose_tie(src, m, None if target is None else target["id"])
        b.moved.add(k)
        if target is not None:
            _forget_lost(target, k)
            target["members"].append(_member(b.static, k, reason))
    new_seed = op.get("new_seed")
    for tok in [new_seed] if isinstance(new_seed, str) else list(new_seed or []):
        key = _key(b.static, b.intent, tok)
        holder = _holder(d, key)
        if holder is None:
            raise EditError("invalid_plan", f"new_seed {tok} is in no cluster")
        if holder.get("seed") is not None:
            raise EditError("invalid_plan", f"new_seed {tok}: its cluster {holder['id']} still has a seed")
        holder["seed"] = {"id": key, "ref": _ref(b.static, key)}
        o.touched.add(holder["id"])
    if unseeded:
        o.extra["unseeded"] = sorted(c for c in unseeded if _cluster(d, c).get("seed") is None)
        if not o.extra["unseeded"]:
            del o.extra["unseeded"]


def _merge(d: dict[str, Any], op: Mapping[str, Any], b: _Batch, o: _Op) -> None:
    src = _cluster(d, op.get("cluster"))
    dst = _cluster(d, op.get("into"))
    if dst["id"] in _subtree(d, src["id"]):
        raise EditError(
            "invalid_plan", f"{dst['id']} is {src['id']} or below it; merge into a cluster outside it"
        )
    reason = _reason(op)
    o.touched |= {src["id"], dst["id"]}
    moved = [dict(m) for m in src["members"]]
    if reason:
        for m in moved:
            m["reason"] = reason
    for m in moved:
        _forget_lost(dst, m["id"])
    dst["members"].extend(moved)
    b.moved |= {m["id"] for m in moved}
    for t in src.get("ties_lost") or []:
        if not any(m["id"] == t["id"] for m in dst["members"]):
            dst["ties_lost"] = [x for x in dst.get("ties_lost") or [] if x["id"] != t["id"]] + [t]
    _merge_slack(dst, src.get("member_slack_mm"))
    region = _region_in_effect(d, src["id"])
    if region is not None and moved and _region_in_effect(d, dst["id"]) != region:
        # the merged members now follow the target's region (or none): said, not silently dropped
        o.extra["region_lost"] = sorted(m["id"] for m in moved)
    kids = _children(d, src["id"])
    for x in kids:
        x["parent"] = dst["id"]
        o.touched.add(x["id"])
    _keep_region(d, kids, region, o)
    if dst.get("seed") is None and not kids and not _children(d, dst["id"]):
        dst["seed"] = src.get("seed")
    d["clusters"] = [x for x in d["clusters"] if x is not src]
    _drop_body(d, src["id"])
    o.extra["moved"] = len(moved)


def _region(d: dict[str, Any], op: Mapping[str, Any], o: _Op) -> None:
    region = op.get("region")
    if not isinstance(region, Mapping) or "id" not in region:
        raise EditError("invalid_plan", "set_region needs a region with an id")
    o.touched.add(str(region["id"]))
    d["regions"] = [r for r in d.get("regions") or [] if r["id"] != region["id"]]
    d["regions"].append(copy.deepcopy(dict(region)))


def _params(d: dict[str, Any], op: Mapping[str, Any]) -> None:
    patch = op.get("params")
    if not isinstance(patch, Mapping):
        raise EditError("invalid_plan", "params needs an object")
    merged = copy.deepcopy(d.get("params") or {})
    for k, v in patch.items():
        if isinstance(v, Mapping) and isinstance(merged.get(k), dict):
            merged[k].update(v)
        else:
            merged[k] = v
    try:
        d["params"] = from_doc(merged).to_doc()
    except ParamError as exc:
        raise EditError("invalid_plan", f"{exc.path}: {exc.message}") from exc


def _apply_one(d: dict[str, Any], op: Mapping[str, Any], b: _Batch, o: _Op) -> None:
    name = op.get("op")
    if name == "set":
        _set(d, op, b, o)
    elif name == "add":
        _add(d, op, b, o)
    elif name == "remove":
        _remove(d, op, b, o)
    elif name == "move_members":
        _move(d, op, b, o)
    elif name == "merge_into":
        _merge(d, op, b, o)
    elif name == "set_parent":
        c = _cluster(d, op.get("cluster"))
        old = c.get("parent")
        _reparent(d, c["id"], op.get("parent"))
        o.touched |= {c["id"], *(x for x in (old, op.get("parent")) if x)}
    elif name == "set_region":
        _region(d, op, o)
    elif name == "remove_region":
        o.touched.add(str(op.get("id")))
        d["regions"] = [r for r in d.get("regions") or [] if r["id"] != op.get("id")]
    elif name == "reset":
        c = _cluster(d, op.get("cluster"))
        o.touched.add(c["id"])
        c["status"] = "todo"
        _drop_body(d, c["id"])
    elif name == "params":
        _params(d, op)
    elif name == "review":
        if op.get("state") == "reviewed":
            raise EditError(
                "forbidden_review", "a person sets reviewed in the window; an MCP client may set skipped"
            )
        if op.get("state") != "skipped":
            raise EditError("invalid_plan", "review state must be skipped")
    else:
        raise EditError("invalid_plan", f"unknown op {name!r}; ops: {', '.join(OPS)}")


# --------------------------------------------------------------------------- end of the batch


def _settle(d: dict[str, Any], b: _Batch) -> list[str]:
    """Dissolve the clusters left with no members and no children (repeatedly: a block may empty in turn),
    drop ``single`` marks that no longer fit, and name a cluster left without a seed. Returns the dissolved
    ids in order."""
    dissolved: list[str] = []
    while True:
        parents = {c.get("parent") for c in d["clusters"]}
        empty = [c for c in d["clusters"] if not c["members"] and c["id"] not in parents]
        if not empty:
            break
        for c in empty:
            if c["id"] in b.added:
                raise EditError(
                    "invalid_plan",
                    f"{c['id']} was added but has no members and no children: give it members or children "
                    "in the same call",
                    [c["id"]],
                )
            dissolved.append(c["id"])
            _drop_body(d, c["id"])
        gone = {c["id"] for c in empty}
        d["clusters"] = [c for c in d["clusters"] if c["id"] not in gone]
    parents = {c.get("parent") for c in d["clusters"]}
    own = {c["id"]: {m["id"] for m in c["members"]} for c in d["clusters"]}
    for c in d["clusters"]:
        ms = c.get("member_slack_mm")
        if ms and b.moved & set(ms):
            below = set().union(*(own[x] for x in _subtree(d, c["id"])))
            for k in (b.moved & set(ms)) - below:
                del ms[k]
            if not ms:
                del c["member_slack_mm"]
    for c in d["clusters"]:
        if c.get("single") and (len(c["members"]) != 1 or c["id"] in parents):
            c.pop("single", None)
            c.pop("single_reason", None)
        if c.get("seed") is None and c["id"] not in parents:
            raise EditError(
                "invalid_plan",
                f"{c['id']} has members but no seed and no children: give new_seed on move_members, set "
                "fields.seed, or move its members out",
                [c["id"]],
            )
    return dissolved


def _subjects(d: Mapping[str, Any], path: str) -> set[str]:
    """Cluster and region ids a ``PlanError`` path is about."""
    m = _PATH_RE.match(path)
    if m is None:
        return set()
    items = d.get(m.group(1)) or []
    i = int(m.group(2))
    if i >= len(items):
        return set()
    item = items[i]
    out = {str(item.get("id"))}
    if m.group(3) in ("region", "parent") and item.get(m.group(3)) is not None:
        out.add(str(item[m.group(3)]))
    return out


def _blame(touched: Sequence[set[str]], subjects: set[str]) -> int:
    for i in range(len(touched) - 1, -1, -1):
        if touched[i] & subjects:
            return i
    return len(touched) - 1


def _view(c: Mapping[str, Any]) -> Any:
    seed = (c.get("seed") or {}).get("id")
    members = sorted((m["id"], m.get("reason")) for m in c["members"])
    return (seed, members, [c.get(f) for f in _EDIT_VIEW])


def apply_ops(
    plan_doc: Mapping[str, Any],
    ops: Sequence[Mapping[str, Any]],
    static: BoardStatic,
    intent: Mapping[str, Any],
    actor: str,
    *,
    at: str | None = None,
    tool: str = "propose_assembly",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Apply ``ops`` in order on a copy of ``plan_doc`` as one sequence (see the module text). All or
    nothing: when any op fails the returned document is the input (normalised) and ``results[i].error``
    says why, so the caller writes nothing. On success the document is normalised (hash set, ``changed``
    stamped), the clusters an op changed carry ``edited_by`` (and ``origin`` of the actor unless it is the
    proposer), and a ``review: skipped`` op is bound to the final plan hash. ``results`` has one
    ``{index, op, ok, error?}`` per op, plus what the op did when that is not obvious (``members_to``,
    ``moved``, ``unseeded``, ``dissolved``)."""
    base = model.normalize(plan_doc, static)
    d = copy.deepcopy(base)
    before = {c["id"]: _view(c) for c in d["clusters"]}
    b = _Batch(static, intent, actor)
    results: list[dict[str, Any]] = []
    touched: list[set[str]] = []
    skipped_by_actor = False
    for i, op in enumerate(ops):
        trial = copy.deepcopy(d)  # an op that fails leaves nothing behind, so later ops report their own
        res: dict[str, Any] = {"index": i, "op": op.get("op"), "ok": True}
        o = _Op()
        try:
            _apply_one(trial, op, b, o)
            d = trial
            res.update(o.extra)
            skipped_by_actor = skipped_by_actor or op.get("op") == "review"
        except EditError as exc:
            res.update(ok=False, error={"code": exc.code, "message": exc.message})
        touched.append(o.touched)
        results.append(res)
    if not results or any(not r["ok"] for r in results):
        return base, results
    try:
        dissolved = _settle(d, b)
        model.validate(d)
    except EditError as exc:
        results[_blame(touched, exc.subjects)].update(
            ok=False, error={"code": exc.code, "message": exc.message}
        )
        return base, results
    except model.PlanError as exc:
        i = _blame(touched, _subjects(d, exc.path))
        results[i].update(ok=False, error={"code": exc.code, "message": f"{exc.path}: {exc.message}"})
        return base, results
    for cid in dissolved:
        res = results[_blame(touched, {cid})]
        res["dissolved"] = [*res.get("dissolved", []), cid]
    if origin_of(actor) != "proposer":
        for c in d["clusters"]:
            if c["id"] not in before or before[c["id"]] != _view(c):
                c["edited_by"] = actor[: model.ACTOR_MAX]
                c["origin"] = origin_of(actor)
    d["changed"] = {"by": actor, "at": at, "tool": tool}
    out = model.normalize(d, static)
    if skipped_by_actor:
        out["review"] = {"state": "skipped", "by": actor, "at": at, "plan_hash": out["plan_hash"]}
    return out, results


def diff(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> dict[str, Any]:
    """Clusters added, removed and changed (with the names of the fields that differ), by id, sorted."""
    a = {c["id"]: c for c in (old or {}).get("clusters", [])}
    b = {c["id"]: c for c in new.get("clusters", [])}

    def view(c: Mapping[str, Any], f: str) -> Any:
        if f == "seed":
            return (c.get("seed") or {}).get("id")
        if f == "members":
            return sorted(m["id"] for m in c["members"])
        return c.get(f)

    changed: list[dict[str, Any]] = []
    for cid in sorted(set(a) & set(b)):
        fields = [f for f in DIFF_FIELDS if view(a[cid], f) != view(b[cid], f)]
        if fields:
            changed.append({"id": cid, "fields": fields})
    return {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b)), "changed": changed}


def _part_sets(doc: Mapping[str, Any]) -> tuple[dict[str, frozenset[str]], dict[str, int]]:
    """Every cluster's parts (its members and those of every cluster below it) and its depth."""
    clusters = doc.get("clusters") or []
    own = {c["id"]: {m["id"] for m in c.get("members") or []} for c in clusters}
    parent = {c["id"]: c.get("parent") for c in clusters}
    kids: dict[Any, list[str]] = {}
    for c in clusters:
        kids.setdefault(c.get("parent"), []).append(c["id"])
    parts: dict[str, frozenset[str]] = {}
    depth: dict[str, int] = {}

    def walk(cid: str, d: int) -> frozenset[str]:
        depth[cid] = d
        got = set(own[cid])
        for k in kids.get(cid, []):
            if d < model.MAX_DEPTH:
                got |= walk(k, d + 1)
        parts[cid] = frozenset(got)
        return parts[cid]

    for cid in kids.get(None, []):
        walk(cid, 0)
    for cid in own:  # (a cluster under a missing parent)
        if cid not in parts and parent.get(cid) not in own:
            walk(cid, 0)
    return parts, depth


def carry_over(old: Mapping[str, Any] | None, new: dict[str, Any]) -> list[str]:
    """Keep the run's work when a plan is replaced. ``new`` is changed in place.

    A new cluster is matched to an old one with exactly the same parts (members and everything below it);
    clusters nested with the same parts pair up by depth, inner with inner and outer with outer. A matched
    cluster keeps a ``todo`` or ``skipped`` status. It keeps ``staged`` or ``placed``, and its progress
    entries (body, attempts, fails, seeds, renamed to the new id), only when it is unchanged as a whole: the
    same seed, slack and per-member slack, the same region holding it (its own or inherited, drawn the
    same), and every cluster below it matched and unchanged the same way, child for child. Otherwise it
    starts over at ``todo`` without its body: a placed body over parts the runner would stage again would
    leave them beside the outline and read the runner's own moves as a person's. Returns the ids of old
    staged or placed clusters that start over. Board holds (``held``) and the run's seed and log stay."""
    if not old:
        return []
    old_parts, old_depth = _part_sets(old)
    new_parts, new_depth = _part_sets(new)
    old_by = {c["id"]: c for c in old.get("clusters") or []}
    new_by = {c["id"]: c for c in new.get("clusters") or []}

    def by_set(
        parts: Mapping[str, frozenset[str]], depth: Mapping[str, int]
    ) -> dict[frozenset[str], list[str]]:
        out: dict[frozenset[str], list[str]] = {}
        for cid in sorted(parts, key=lambda c: (-depth[c], c)):  # inner first
            if parts[cid]:
                out.setdefault(parts[cid], []).append(cid)
        return out

    olds, news = by_set(old_parts, old_depth), by_set(new_parts, new_depth)
    rename = {o: n for key, os_ in olds.items() for o, n in zip(os_, news.get(key, []), strict=False)}
    back = {n: o for o, n in rename.items()}

    def kids(by: Mapping[str, Mapping[str, Any]]) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {cid: set() for cid in by}
        for c in by.values():
            if c.get("parent") in out:
                out[c["parent"]].add(c["id"])
        return out

    old_kids, new_kids = kids(old_by), kids(new_by)
    whole: dict[str, bool] = {}

    def unchanged(n: str, depth: int = 0) -> bool:
        if n not in whole:
            o = back.get(n)
            whole[n] = (
                o is not None
                and depth <= model.MAX_DEPTH
                and all(_same(old_by[o].get(f), new_by[n].get(f)) for f in _KEPT_FIELDS)
                and _region_held(old, o) == _region_held(new, n)
                and {rename.get(k) for k in old_kids[o]} == new_kids[n]
                and all(unchanged(k, depth + 1) for k in new_kids[n])
            )
        return whole[n]

    kept_ids: dict[str, str] = {}
    for c in new.get("clusters") or []:
        o = back.get(c["id"])
        if o is None:
            if c.get("status") in ("staged", "placed"):  # nothing of the old run backs it
                c["status"] = "todo"
            continue
        st = old_by[o].get("status", "todo")
        if st in ("staged", "placed") and not unchanged(c["id"]):
            st = "todo"
        c["status"] = st
        if unchanged(c["id"]):
            kept_ids[o] = c["id"]
    prog = old.get("progress")
    if isinstance(prog, Mapping):
        kept: dict[str, Any] = {}
        for k, v in prog.items():
            if k == "bodies" and isinstance(v, Mapping):
                kept[k] = {kept_ids[cid]: copy.deepcopy(b) for cid, b in v.items() if cid in kept_ids}
            elif k in ("attempts", "fails", "seeds") and isinstance(v, Mapping):
                out: dict[str, Any] = {}
                for key, x in v.items():
                    phase, _, cid = str(key).partition(":")
                    if cid in kept_ids:
                        out[f"{phase}:{kept_ids[cid]}"] = copy.deepcopy(x)
                kept[k] = out
            elif k == "fill":
                old_all = frozenset().union(*old_parts.values()) if old_parts else frozenset()
                new_all = frozenset().union(*new_parts.values()) if new_parts else frozenset()
                if old_all == new_all:  # the same loose parts: the fill step's outcome still holds
                    kept[k] = v
            else:
                kept[k] = copy.deepcopy(v)
        new["progress"] = kept
    return sorted(
        cid
        for cid, c in old_by.items()
        if c.get("status", "todo") in ("staged", "placed") and cid not in kept_ids
    )


_KEPT_FIELDS: Final = ("seed", "slack_mm", "member_slack_mm")
"""Fields that must not change for a staged or placed cluster to stay so across a replace (and the region
that holds it, see ``_region_held``)."""


def _region_held(d: Mapping[str, Any], cid: str) -> tuple[str, Any] | None:
    """The region in effect for ``cid`` (its own, else the nearest ancestor's) with its definition: a placed
    body stays only while the same region, drawn the same way, holds it."""
    rid = _region_in_effect({"clusters": list(d.get("clusters") or [])}, cid)
    if rid is None:
        return None
    return (rid, next((r for r in d.get("regions") or [] if r.get("id") == rid), None))


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, Mapping) and "id" in a and isinstance(b, Mapping) and "id" in b:  # a seed: by its id
        return a["id"] == b["id"]
    return (None if a == {} else a) == (None if b == {} else b)  # (no per-member slack either way)
