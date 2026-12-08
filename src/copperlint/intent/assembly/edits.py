# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""Plan edits (``propose_assembly`` ops) on the plan document. Pure: a document goes in, a new document and
one result per op come out; nothing is written here.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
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
)
MAX_OPS: Final = 20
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
    "status",
    "origin",
)


class EditError(Exception):
    """One op failed; ``code`` is the contract's error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def origin_of(actor: str) -> str:
    """Cluster origin for an actor name: ``person`` (window, CLI user), ``proposer`` (the code) or
    ``planner`` (an MCP client or chat)."""
    if actor == "proposer":
        return "proposer"
    if actor in ("person", "window", "user") or actor.startswith(("person:", "window:")):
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


def _drop_member_slack(d: dict[str, Any], keys: set[str]) -> None:
    for c in d["clusters"]:
        ms = c.get("member_slack_mm")
        if ms:
            for k in keys & set(ms):
                del ms[k]
            if not ms:
                del c["member_slack_mm"]


def _detach_member(d: dict[str, Any], key: str) -> None:
    for c in d["clusters"]:
        c["members"] = [m for m in c["members"] if m["id"] != key]
        if c.get("seed") and c["seed"]["id"] == key:
            c["seed"] = None


def _set(d: dict[str, Any], op: Mapping[str, Any], static: BoardStatic, intent: Mapping[str, Any]) -> None:
    c = _cluster(d, op.get("cluster"))
    fields = op.get("fields")
    if not isinstance(fields, Mapping) or not fields:
        raise EditError("invalid_plan", "set needs fields")
    for name, value in fields.items():
        if name not in SET_FIELDS:
            raise EditError("invalid_plan", f"cannot set {name}")
        if name == "seed":
            key = _key(static, intent, value)
            if key not in {m["id"] for m in c["members"]}:
                raise EditError("invalid_plan", "seed must be an own member")
            c["seed"] = {"id": key, "ref": _ref(static, key)}
        elif name == "member_slack_mm":
            if not isinstance(value, Mapping):
                raise EditError("invalid_plan", "member_slack_mm must be an object")
            ms = dict(c.get("member_slack_mm") or {})
            for tok, mm in value.items():
                key = _key(static, intent, tok)
                if mm is None:
                    ms.pop(key, None)
                else:
                    ms[key] = mm
            if ms:
                c["member_slack_mm"] = ms
            else:
                c.pop("member_slack_mm", None)
        else:
            c[name] = value


def _add(
    d: dict[str, Any], op: Mapping[str, Any], static: BoardStatic, intent: Mapping[str, Any], actor: str
) -> None:
    cid = op.get("id")
    if cid in _clusters(d):
        raise EditError("invalid_plan", f"cluster {cid} exists")
    keys = [_key(static, intent, t) for t in op.get("members") or []]
    for k in keys:
        _detach_check(d, k)
    seed = op.get("seed")
    seed_key = _key(static, intent, seed) if seed is not None else None
    if seed_key is not None and seed_key not in keys:
        raise EditError("invalid_plan", "seed must be one of the members")
    parent = op.get("parent")
    if parent is not None:
        _cluster(d, parent)
    sibs = [c.get("order", 0) for c in d["clusters"] if c.get("parent") == parent]
    order = op.get("order", min(max(sibs, default=-10) + 10, 9999))
    d["clusters"].append(
        {
            "id": cid,
            "label": "",
            "parent": parent,
            "kind": op.get("kind"),
            "domain": None,
            "seed": None if seed_key is None else {"id": seed_key, "ref": _ref(static, seed_key)},
            "members": [{"id": k, "ref": _ref(static, k)} for k in sorted(keys)],
            "region": None,
            "order": order,
            "slack_mm": None,
            "status": "todo",
            "origin": origin_of(actor),
            "note": "",
        }
    )


def _detach_check(d: dict[str, Any], key: str) -> None:
    for c in d["clusters"]:
        if any(m["id"] == key for m in c["members"]):
            raise EditError("invalid_plan", f"{key} is already a member of {c['id']}; use move_members")


def _remove(d: dict[str, Any], op: Mapping[str, Any]) -> None:
    c = _cluster(d, op.get("cluster"))
    d["clusters"] = [x for x in d["clusters"] if x is not c]
    for x in d["clusters"]:
        if x.get("parent") == c["id"]:
            x["parent"] = c.get("parent")
    _drop_member_slack(d, {m["id"] for m in c["members"]})
    bodies = (d.get("progress") or {}).get("bodies")
    if isinstance(bodies, dict):
        bodies.pop(c["id"], None)


def _move(d: dict[str, Any], op: Mapping[str, Any], static: BoardStatic, intent: Mapping[str, Any]) -> None:
    keys = [_key(static, intent, t) for t in op.get("members") or []]
    if not keys:
        raise EditError("invalid_plan", "move_members needs members")
    to = op.get("to")
    target = _cluster(d, to) if to is not None else None
    for k in keys:
        _detach_member(d, k)
    _drop_member_slack(d, set(keys))
    if target is not None:
        target["members"].extend({"id": k, "ref": _ref(static, k)} for k in keys)


def _region(d: dict[str, Any], op: Mapping[str, Any]) -> None:
    region = op.get("region")
    if not isinstance(region, Mapping) or "id" not in region:
        raise EditError("invalid_plan", "set_region needs a region with an id")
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


def _apply_one(
    d: dict[str, Any], op: Mapping[str, Any], static: BoardStatic, intent: Mapping[str, Any], actor: str
) -> None:
    name = op.get("op")
    if name == "set":
        _set(d, op, static, intent)
    elif name == "add":
        _add(d, op, static, intent, actor)
    elif name == "remove":
        _remove(d, op)
    elif name == "move_members":
        _move(d, op, static, intent)
    elif name == "set_parent":
        _cluster(d, op.get("cluster"))["parent"] = op.get("parent")
        if op.get("parent") is not None:
            _cluster(d, op.get("parent"))
    elif name == "set_region":
        _region(d, op)
    elif name == "remove_region":
        d["regions"] = [r for r in d.get("regions") or [] if r["id"] != op.get("id")]
    elif name == "reset":
        c = _cluster(d, op.get("cluster"))
        c["status"] = "todo"
        bodies = (d.get("progress") or {}).get("bodies")
        if isinstance(bodies, dict):
            bodies.pop(c["id"], None)
    elif name == "params":
        _params(d, op)
    elif name == "review":
        if op.get("state") == "reviewed":
            raise EditError("forbidden_review", "only a person sets the review to reviewed")
        if op.get("state") != "skipped":
            raise EditError("invalid_plan", "review state must be skipped")
    else:
        raise EditError("invalid_plan", f"unknown op {name!r}")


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
    """Apply ``ops`` in order on a copy of ``plan_doc``. Each op is all-or-nothing; when any op fails the
    returned document is the input (normalised) and ``results[i].error`` says why, so the caller writes
    nothing. On success the document is normalised (hash set, ``changed`` stamped) and a ``review: skipped``
    op is bound to the final plan hash. ``results`` has one ``{index, op, ok, error?}`` per op."""
    base = model.normalize(plan_doc, static)
    d = copy.deepcopy(base)
    results: list[dict[str, Any]] = []
    skipped_by_actor = False
    for i, op in enumerate(ops):
        trial = copy.deepcopy(d)
        res: dict[str, Any] = {"index": i, "op": op.get("op"), "ok": True}
        try:
            _apply_one(trial, op, static, intent, actor)
            model.validate(trial)
            d = trial
            skipped_by_actor = skipped_by_actor or op.get("op") == "review"
        except EditError as exc:
            res.update(ok=False, error={"code": exc.code, "message": exc.message})
        except model.PlanError as exc:
            res.update(ok=False, error={"code": exc.code, "message": f"{exc.path}: {exc.message}"})
        results.append(res)
    if any(not r["ok"] for r in results):
        return base, results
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
