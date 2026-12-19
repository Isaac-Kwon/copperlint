# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""The assembly plan contract ``copperlint/assembly@0``: validate, load, hash, normalise, summarise. Pure.

The file is a mapping (parsed YAML or JSON). Lengths are mm in the file and int nm inside.

Two hashes:
- ``plan_hash`` covers the plan part only (membership, nesting, order, regions, slack, params), never status,
  labels, refs, notes, provenance (``edited_by``, member ``reason``, ``single``, ``ties_lost``), review or
  progress. A review is bound to it, so a label or note edit never drops what a person reviewed.
- ``doc_hash`` covers every field an edit can change: the plan part, labels, notes, provenance and the
  review. It leaves out what the runner writes while it works (cluster ``status``, ``progress``), the
  ``changed`` stamp, the stored hashes and the display refs. ``propose_assembly``'s ``expected_doc_hash``
  compares with it, so a concurrent edit of any field is refused.

A cluster's ``region`` holds it and everything under it: a cluster without one takes the nearest ancestor's
(``Plan.cluster_region``), resolved when the plan is loaded, so the file and ``plan_hash`` carry only what was
written. An edit that removes a cluster writes its region into the children that would lose it.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import yaml

from copperlint.core.model import BoardStatic, static_hash
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
from copperlint.intent.assembly.params import ParamError, Params, from_doc
from copperlint.rules.tokens import resolve_token

SCHEMA: Final = "copperlint/assembly@0"
KINDS: Final = (
    "power",
    "clock",
    "analog_fe",
    "converter",
    "reference",
    "digital",
    "connector",
    "glue",
    "block",
    "protection",
    "switch",
    "relay",
    "driver",
    "indicator",
    "passive_network",
)
"""What a cluster is, for the reader and the window; the runner treats every kind alike. The last six are the
functional kinds a planner writes (a protection network, an analog switch, a relay, a driver, an indicator, a
passive network)."""
DOMAINS: Final = ("analog", "digital", "power", "mixed", None)
STATUSES: Final = ("todo", "staged", "placed", "skipped")
ORIGINS: Final = ("proposer", "planner", "person", "fill")
"""``fill``: a leaf the automation formed inside a planner group (``start: planner`` with ``fill``)."""
REVIEW_STATES: Final = ("none", "skipped", "reviewed")
EDGES: Final = ("N", "E", "S", "W")
MAX_DEPTH: Final = 8
MAX_SLACK_MM: Final = 50
TEXT_MAX: Final = 200
"""Longest member ``reason``, ``single_reason`` and ``unassigned_ok`` reason."""
PATTERN_TEXT_MAX: Final = 128
"""Longest cluster ``pattern`` and ``channel``."""
NOTE_MAX: Final = 1000
"""Longest cluster ``note`` (a planner cites the documentation there)."""
LABEL_MAX: Final = 60
TOKEN_MAX: Final = 200
"""Longest part name (reference or symbol path) a spec may give."""
ACTOR_MAX: Final = 80
ID_RE: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,47}$")
KEY_RE: Final = re.compile(r"^((/[0-9A-Za-z-]+)+|fp:[0-9A-Za-z-]+)$")
HASH_RE: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
COORD_MM: Final = 2000
TOP_KEYS: Final = (
    "schema",
    "board",
    "intent_hash",
    "params",
    "clusters",
    "regions",
    "review",
    "changed",
    "plan_hash",
    "progress",
    "unassigned_ok",
)
CLUSTER_KEYS: Final = (
    "id",
    "label",
    "parent",
    "kind",
    "domain",
    "seed",
    "members",
    "region",
    "order",
    "slack_mm",
    "member_slack_mm",
    "status",
    "origin",
    "edited_by",
    "note",
    "single",
    "single_reason",
    "ties_lost",
    "pattern",
    "channel",
    "placement",
    "ask_person",
    "layout_from",
)
PLACEMENTS: Final = ("ai", "person", "person_inside")
LAYOUT_KEYS: Final = ("cluster", "rot_deg", "mirror", "by", "offset")
LAYOUT_ROTS: Final = (0, 90, 180, 270)
LAYOUT_MIRRORS: Final = ("none", "x", "y")
LAYOUT_BY: Final = ("sheet", "offset")
LAYOUT_OFFSET_MAX: Final = 1000
MEMBER_KEYS: Final = ("id", "ref", "tie", "via", "reason")
TIE_LOST_KEYS: Final = ("id", "ref", "tie", "via", "to")


class PlanError(ValueError):
    """A plan problem. ``code`` is the error code of the contract (``invalid_plan``, ``plan_board_mismatch``,
    ``forbidden_review``, ...), ``path`` the JSON path of the offending field."""

    def __init__(self, code: str, path: str, message: str) -> None:
        super().__init__(f"{code} at {path}: {message}")
        self.code = code
        self.path = path
        self.message = message


def _bad(path: str, message: str) -> PlanError:
    return PlanError("invalid_plan", path, message)


# --------------------------------------------------------------------------- text


def loads(text: str, *, is_json: bool = False) -> dict[str, Any]:
    """Parse the file text (YAML, or JSON with ``is_json``) to a mapping."""
    try:
        doc: Any = json.loads(text) if is_json else yaml.safe_load(text)
    except (ValueError, yaml.YAMLError) as exc:
        raise _bad("$", f"not parseable: {exc}") from exc
    if not isinstance(doc, dict):
        raise _bad("$", "the plan must be a mapping")
    return doc


def dumps(doc: Mapping[str, Any]) -> str:
    """Deterministic YAML text of a plan document (block style, key order kept, LF)."""
    return yaml.safe_dump(
        _plain(doc), sort_keys=False, default_flow_style=False, allow_unicode=True, width=110
    )


def dumps_json(doc: Mapping[str, Any]) -> str:
    return json.dumps(_plain(doc), indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _plain(x: Any) -> Any:
    if isinstance(x, Mapping):
        return {str(k): _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    return x


# --------------------------------------------------------------------------- validation


def _obj(v: Any, path: str, keys: Sequence[str], required: Sequence[str] = ()) -> Mapping[str, Any]:
    if not isinstance(v, Mapping):
        raise _bad(path, "must be an object")
    for k in v:
        if k not in keys:
            raise _bad(f"{path}.{k}", "unknown field")
    for k in required:
        if k not in v:
            raise _bad(f"{path}.{k}", "required")
    return v


def _str(v: Any, path: str, pattern: re.Pattern[str] | None = None, *, max_len: int | None = None) -> str:
    if not isinstance(v, str) or (pattern is not None and not pattern.match(v)):
        raise _bad(path, "wrong string")
    if max_len is not None and len(v) > max_len:
        raise _bad(path, f"longer than {max_len}")
    return v


def _mm(v: Any, path: str, lo: float = 0, hi: float = MAX_SLACK_MM) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise _bad(path, f"must be a number in [{lo}, {hi}]")
    return float(v)


def _seg_cross(p: tuple[int, int], q: tuple[int, int], r: tuple[int, int], s: tuple[int, int]) -> bool:
    def orient(a: tuple[int, int], b: tuple[int, int], c: tuple[int, int]) -> int:
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return (v > 0) - (v < 0)

    def on(a: tuple[int, int], b: tuple[int, int], c: tuple[int, int]) -> bool:
        return min(a[0], b[0]) <= c[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= c[1] <= max(a[1], b[1])

    o1, o2, o3, o4 = orient(p, q, r), orient(p, q, s), orient(r, s, p), orient(r, s, q)
    if o1 != o2 and o3 != o4:
        return True
    return (
        (o1 == 0 and on(p, q, r))
        or (o2 == 0 and on(p, q, s))
        or (o3 == 0 and on(r, s, p))
        or (o4 == 0 and on(r, s, q))
    )


def _simple(points: list[tuple[int, int]]) -> bool:
    n = len(points)
    if len(set(points)) != n:
        return False
    for i in range(n):
        a, b = points[i], points[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i or (j + 1) % n == i or (i + 1) % n == j:
                continue
            if _seg_cross(a, b, points[j], points[(j + 1) % n]):
                return False
    return True


def _validate_region(r: Any, path: str) -> None:
    obj = _obj(r, path, ("id", "domain", "polygon_mm", "edge_band"), ("id",))
    _str(obj["id"], f"{path}.id", ID_RE)
    if obj.get("domain") not in DOMAINS:
        raise _bad(f"{path}.domain", "not a domain")
    if ("polygon_mm" in obj) == ("edge_band" in obj):
        raise _bad(path, "exactly one of polygon_mm and edge_band")
    if "polygon_mm" in obj:
        pts = obj["polygon_mm"]
        if not isinstance(pts, list) or not 3 <= len(pts) <= 64:
            raise _bad(f"{path}.polygon_mm", "3 to 64 points")
        ring: list[tuple[int, int]] = []
        for i, p in enumerate(pts):
            if not isinstance(p, list) or len(p) != 2:
                raise _bad(f"{path}.polygon_mm[{i}]", "a point is [x, y]")
            x = _mm(p[0], f"{path}.polygon_mm[{i}][0]", -COORD_MM, COORD_MM)
            y = _mm(p[1], f"{path}.polygon_mm[{i}][1]", -COORD_MM, COORD_MM)
            ring.append((mm_to_nm(x), mm_to_nm(y)))
        area2 = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1], strict=True))
        if area2 == 0 or not _simple(ring):
            raise _bad(f"{path}.polygon_mm", "polygon is not simple")
    else:
        eb = _obj(obj["edge_band"], f"{path}.edge_band", ("edge", "depth_mm"), ("edge", "depth_mm"))
        if eb["edge"] not in EDGES:
            raise _bad(f"{path}.edge_band.edge", "must be N, E, S or W")
        d = eb["depth_mm"]
        if isinstance(d, bool) or not isinstance(d, (int, float)) or not 0 < d <= 100:
            raise _bad(f"{path}.edge_band.depth_mm", "must be in (0, 100]")


def layout_form(v: Any, path: str) -> dict[str, Any]:
    """The normal form of a ``layout_from`` value: ``{cluster, rot_deg, mirror, by}`` plus ``offset`` when
    ``by`` is ``offset``. Raises ``PlanError`` on a wrong shape."""
    obj = _obj(v, path, LAYOUT_KEYS, ("cluster",))
    out: dict[str, Any] = {"cluster": _str(obj["cluster"], f"{path}.cluster", ID_RE)}
    rot = obj.get("rot_deg", 0)
    if isinstance(rot, bool) or not isinstance(rot, int) or rot not in LAYOUT_ROTS:
        raise _bad(f"{path}.rot_deg", "must be 0, 90, 180 or 270")
    out["rot_deg"] = rot
    mirror = obj.get("mirror", "none")
    if mirror not in LAYOUT_MIRRORS:
        raise _bad(f"{path}.mirror", "must be none, x or y")
    out["mirror"] = mirror
    by = obj.get("by", "sheet")
    if by not in LAYOUT_BY:
        raise _bad(f"{path}.by", "must be sheet or offset")
    out["by"] = by
    if "offset" in obj and obj["offset"] is not None:
        off = obj["offset"]
        if (
            isinstance(off, bool)
            or not isinstance(off, int)
            or not -LAYOUT_OFFSET_MAX <= off <= LAYOUT_OFFSET_MAX
        ):
            raise _bad(f"{path}.offset", f"must be an integer in [-{LAYOUT_OFFSET_MAX}, {LAYOUT_OFFSET_MAX}]")
        if by != "offset":
            raise _bad(f"{path}.offset", "only with by: offset")
        out["offset"] = off
    elif by == "offset":
        raise _bad(f"{path}.offset", "by: offset needs offset")
    return out


def _depths(parents: Mapping[str, str | None]) -> dict[str, int]:
    out: dict[str, int] = {}
    for cid in parents:
        seen: list[str] = []
        cur: str | None = cid
        while cur is not None and cur not in out:
            if cur in seen:
                raise _bad(f"clusters[{list(parents).index(cid)}].parent", "parent cycle")
            seen.append(cur)
            cur = parents[cur]
        base = 0 if cur is None else out[cur]
        for c in reversed(seen):
            base += 1
            out[c] = base
    return out


def validate(doc: Any) -> Params:
    """Check a plan document against the contract (shape, field rules, semantics). Returns its params.
    Raises ``PlanError('invalid_plan', path, ...)`` on the first problem, in document order."""
    top = _obj(doc, "$", TOP_KEYS, ("schema", "board", "clusters"))
    if top["schema"] != SCHEMA:
        raise _bad("schema", f"must be {SCHEMA}")
    board = _obj(top["board"], "board", ("file", "static_hash"), ("file",))
    _str(board["file"], "board.file")
    if board.get("static_hash") is not None:
        _str(board["static_hash"], "board.static_hash", HASH_RE)
    if top.get("intent_hash") is not None:
        _str(top["intent_hash"], "intent_hash", HASH_RE)
    try:
        params = from_doc(top.get("params"))
    except ParamError as exc:
        raise _bad(exc.path, exc.message) from exc
    regions = top.get("regions") or []
    if not isinstance(regions, list):
        raise _bad("regions", "must be a list")
    region_ids: set[str] = set()
    for i, r in enumerate(regions):
        _validate_region(r, f"regions[{i}]")
        rid = r["id"]
        if rid in region_ids:
            raise _bad(f"regions[{i}].id", "duplicate region id")
        region_ids.add(rid)
    clusters = top["clusters"]
    if not isinstance(clusters, list):
        raise _bad("clusters", "must be a list")
    ids: set[str] = set()
    parents: dict[str, str | None] = {}
    owner: dict[str, str] = {}
    own: dict[str, set[str]] = {}
    layouts: dict[str, tuple[int, dict[str, Any]]] = {}
    for i, c in enumerate(clusters):
        p = f"clusters[{i}]"
        obj = _obj(c, p, CLUSTER_KEYS, ("id", "kind", "members"))
        cid = _str(obj["id"], f"{p}.id", ID_RE)
        if cid in ids:
            raise _bad(f"{p}.id", "duplicate cluster id")
        ids.add(cid)
        parent = obj.get("parent")
        if parent is not None:
            _str(parent, f"{p}.parent", ID_RE)
        parents[cid] = parent
        if obj["kind"] not in KINDS:
            raise _bad(f"{p}.kind", "not a kind")
        if obj.get("domain") not in DOMAINS:
            raise _bad(f"{p}.domain", "not a domain")
        if obj.get("status", "todo") not in STATUSES:
            raise _bad(f"{p}.status", "not a status")
        if obj.get("origin", "proposer") not in ORIGINS:
            raise _bad(f"{p}.origin", "not an origin")
        order = obj.get("order", 0)
        if isinstance(order, bool) or not isinstance(order, int) or not 0 <= order <= 9999:
            raise _bad(f"{p}.order", "must be an integer in 0..9999")
        if obj.get("slack_mm") is not None:
            _mm(obj["slack_mm"], f"{p}.slack_mm")
        for k, most in (("label", LABEL_MAX), ("note", NOTE_MAX)):
            if k in obj:
                _str(obj[k], f"{p}.{k}", max_len=most)
        if obj.get("edited_by") is not None:
            _str(obj["edited_by"], f"{p}.edited_by", max_len=ACTOR_MAX)
        if "single" in obj and not isinstance(obj["single"], bool):
            raise _bad(f"{p}.single", "must be true or false")
        if obj.get("single_reason") is not None:
            _str(obj["single_reason"], f"{p}.single_reason", max_len=TEXT_MAX)
        for k in ("pattern", "channel"):
            if obj.get(k) is not None:
                _str(obj[k], f"{p}.{k}", max_len=PATTERN_TEXT_MAX)
        if obj.get("placement") is not None and obj["placement"] not in PLACEMENTS:
            raise _bad(f"{p}.placement", "not a placement (ai, person, person_inside)")
        if "ask_person" in obj and not isinstance(obj["ask_person"], bool):
            raise _bad(f"{p}.ask_person", "must be true or false")
        if obj.get("layout_from") is not None:
            layouts[cid] = (i, layout_form(obj["layout_from"], f"{p}.layout_from"))
        if obj.get("single") and not (obj.get("single_reason") or "").strip():
            raise _bad(f"{p}.single_reason", "single needs a reason")
        lost = obj.get("ties_lost") or []
        if not isinstance(lost, list):
            raise _bad(f"{p}.ties_lost", "must be a list")
        for j, t in enumerate(lost):
            tp = f"{p}.ties_lost[{j}]"
            to = _obj(t, tp, TIE_LOST_KEYS, ("id",))
            _str(to["id"], f"{tp}.id", KEY_RE)
            for k in ("ref", "tie", "via"):
                if to.get(k) is not None:
                    _str(to[k], f"{tp}.{k}")
            if to.get("to") is not None:
                _str(to["to"], f"{tp}.to", ID_RE)
        members = obj["members"]
        if not isinstance(members, list):
            raise _bad(f"{p}.members", "must be a list")
        mine: set[str] = set()
        for j, m in enumerate(members):
            mp = f"{p}.members[{j}]"
            mo = _obj(m, mp, MEMBER_KEYS, ("id",))
            mid = _str(mo["id"], f"{mp}.id", KEY_RE)
            for k in ("ref", "tie", "via"):
                if k in mo:
                    _str(mo[k], f"{mp}.{k}")
            if "reason" in mo:
                _str(mo["reason"], f"{mp}.reason", max_len=TEXT_MAX)
            if mid in owner:
                raise _bad(f"{mp}.id", f"already a member of {owner[mid]}")
            owner[mid] = cid
            mine.add(mid)
        own[cid] = mine
        region = obj.get("region")
        if region is not None and (not isinstance(region, str) or region not in region_ids):
            raise _bad(f"{p}.region", "unknown region")
    for i, c in enumerate(clusters):
        parent = c.get("parent")
        if parent is not None and parent not in ids:
            raise _bad(f"clusters[{i}].parent", "unknown parent")
    depth = _depths(parents)
    children: dict[str, list[str]] = {cid: [] for cid in ids}
    for cid, par in parents.items():
        if par is not None:
            children[par].append(cid)
    own_placement = {c["id"]: c.get("placement") for c in clusters}
    for i, c in enumerate(clusters):
        cid = c["id"]
        p = f"clusters[{i}]"
        if own_placement[cid] == "person":
            above = parents.get(cid)
            if above is not None and _effective_placement(above, parents, own_placement) == "person_inside":
                raise _bad(
                    f"{p}.placement",
                    "a part held by a person cannot move inside a body the run moves",
                )
        if depth[cid] > MAX_DEPTH:
            raise _bad(f"{p}.parent", f"nesting deeper than {MAX_DEPTH}")
        if cid in layouts:
            _check_layout(cid, layouts, parents, f"{p}.layout_from")
        seed = c.get("seed")
        if seed is None:
            if not children[cid]:
                raise _bad(f"{p}.seed", "null only for a cluster with children")
        else:
            so = _obj(seed, f"{p}.seed", ("id", "ref"), ("id",))
            if so["id"] not in own[cid]:
                raise _bad(f"{p}.seed.id", "seed is not an own member")
        ms = c.get("member_slack_mm") or {}
        if not isinstance(ms, dict):
            raise _bad(f"{p}.member_slack_mm", "must be an object")
        below = _subtree(cid, children)
        allowed = set().union(*(own[x] for x in below))
        for k, v in ms.items():
            if k not in allowed:
                raise _bad(f"{p}.member_slack_mm.{k}", "not a member of this cluster or a descendant")
            if v is not None:
                _mm(v, f"{p}.member_slack_mm.{k}")
    ok = top.get("unassigned_ok") or []
    if not isinstance(ok, list):
        raise _bad("unassigned_ok", "must be a list")
    for i, u in enumerate(ok):
        up = f"unassigned_ok[{i}]"
        uo = _obj(u, up, ("id", "ref", "reason"), ("id",))
        _str(uo["id"], f"{up}.id", KEY_RE)
        if uo.get("ref") is not None:
            _str(uo["ref"], f"{up}.ref")
        if uo.get("reason") is not None:
            _str(uo["reason"], f"{up}.reason", max_len=TEXT_MAX)
        if uo["id"] in owner:
            raise _bad(f"{up}.id", f"a member of {owner[uo['id']]}, so not unassigned")
    rv = top.get("review")
    if rv is not None:
        ro = _obj(rv, "review", ("state", "by", "at", "plan_hash"))
        if ro.get("state", "none") not in REVIEW_STATES:
            raise _bad("review.state", "not a review state")
        if ro.get("plan_hash") is not None:
            _str(ro["plan_hash"], "review.plan_hash", HASH_RE)
    if top.get("plan_hash") is not None:
        _str(top["plan_hash"], "plan_hash", HASH_RE)
    return params


def _check_layout(
    cid: str, layouts: Mapping[str, tuple[int, dict[str, Any]]], parents: Mapping[str, str | None], path: str
) -> None:
    """``layout_from`` of ``cid`` names another cluster that is neither above nor below it, and the chain of
    sources never comes back."""
    src = layouts[cid][1]["cluster"]
    if src == cid:
        raise _bad(f"{path}.cluster", "a cluster cannot take its layout from itself")
    if src not in parents:
        raise _bad(f"{path}.cluster", "unknown cluster")

    def above(x: str, top: str) -> bool:
        cur = parents.get(x)
        seen = 0
        while cur is not None and seen <= len(parents):
            if cur == top:
                return True
            cur, seen = parents.get(cur), seen + 1
        return False

    if above(cid, src) or above(src, cid):
        raise _bad(f"{path}.cluster", "the source must not be an ancestor or a descendant")
    cur, seen = src, 0
    while cur in layouts and seen <= len(layouts):
        cur = layouts[cur][1]["cluster"]
        if cur == cid:
            raise _bad(f"{path}.cluster", "layout_from cycle")
        seen += 1


def _effective_placement(cid: str | None, parents: Mapping[str, str | None], own: Mapping[str, Any]) -> str:
    """The placement in effect for ``cid``: its own value, else the nearest ancestor's, else ``ai``."""
    seen = 0
    while cid is not None and seen <= len(parents):
        if own.get(cid) is not None:
            return str(own[cid])
        cid = parents.get(cid)
        seen += 1
    return "ai"


def _subtree(cid: str, children: Mapping[str, Sequence[str]]) -> list[str]:
    out = [cid]
    for c in children[cid]:
        out.extend(_subtree(c, children))
    return out


# --------------------------------------------------------------------------- hash and review


def _nm(mm: Any) -> int | None:
    return None if mm is None else mm_to_nm(mm)


def plan_hash(doc: Mapping[str, Any]) -> str:
    """``sha256:`` of the plan part of ``doc`` (see the module text). Needs a valid document."""
    params = from_doc(doc.get("params"))
    clusters: list[dict[str, Any]] = []
    for c in sorted(doc["clusters"], key=lambda c: c["id"]):
        seed = c.get("seed")
        clusters.append(
            {
                "id": c["id"],
                "parent": c.get("parent"),
                "kind": c["kind"],
                "domain": c.get("domain"),
                "seed": None if seed is None else seed["id"],
                "members": sorted(m["id"] for m in c["members"]),
                "region": c.get("region"),
                "order": c.get("order", 0),
                "slack": _nm(c.get("slack_mm")),
                "member_slack": [[k, _nm(v)] for k, v in sorted((c.get("member_slack_mm") or {}).items())],
            }
        )
        if c.get("placement") is not None:  # only when present: plans without it keep their hash
            clusters[-1]["placement"] = c["placement"]
        if c.get("layout_from") is not None:  # only when present, as above
            lay = layout_form(c["layout_from"], "layout_from")
            clusters[-1]["layout_from"] = [
                lay["cluster"],
                lay["rot_deg"],
                lay["mirror"],
                lay["by"],
                lay.get("offset"),
            ]
    regions: list[dict[str, Any]] = []
    for r in sorted(doc.get("regions") or [], key=lambda r: r["id"]):
        item: dict[str, Any] = {"id": r["id"], "domain": r.get("domain")}
        if "polygon_mm" in r:
            item["polygon"] = [[mm_to_nm(x), mm_to_nm(y)] for x, y in r["polygon_mm"]]
        else:
            item["edge_band"] = [r["edge_band"]["edge"], mm_to_nm(r["edge_band"]["depth_mm"])]
        regions.append(item)
    canonical = {
        "board": doc["board"]["file"],
        "params": params.hash_form(),
        "clusters": clusters,
        "regions": regions,
    }
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def doc_hash(doc: Mapping[str, Any]) -> str:
    """``sha256:`` of every field an edit can change (see the module text); the hash ``expected_doc_hash``
    compares with. Order-free: clusters, members, regions and ties by id. Works on any mapping that has the
    plan's shape (the stored file), validated or not."""
    clusters: list[dict[str, Any]] = []
    for c in sorted(doc.get("clusters") or [], key=lambda c: str(c.get("id"))):
        item = {k: v for k, v in c.items() if k not in ("status", "members", "seed", "ties_lost")}
        seed = c.get("seed")
        item["seed"] = None if not seed else seed.get("id")
        item["members"] = [
            {k: v for k, v in m.items() if k != "ref"}
            for m in sorted(c.get("members") or [], key=lambda m: str(m.get("id")))
        ]
        item["ties_lost"] = [
            {k: v for k, v in t.items() if k != "ref"}
            for t in sorted(c.get("ties_lost") or [], key=lambda t: str(t.get("id")))
        ]
        clusters.append(item)
    canonical = {
        "board": (doc.get("board") or {}).get("file"),
        "params": doc.get("params"),
        "clusters": clusters,
        "regions": sorted(doc.get("regions") or [], key=lambda r: str(r.get("id"))),
        "review": doc.get("review"),
        "unassigned_ok": sorted(
            ({k: v for k, v in u.items() if k != "ref"} for u in doc.get("unassigned_ok") or []),
            key=lambda u: str(u.get("id")),
        ),
    }
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def single_part_leaves(doc: Mapping[str, Any]) -> list[str]:
    """Ids of the leaves with exactly one member that are not marked ``single`` (deliberate), sorted."""
    clusters = doc.get("clusters") or []
    parents = {c.get("parent") for c in clusters}
    return sorted(
        c["id"]
        for c in clusters
        if c["id"] not in parents and len(c.get("members") or []) == 1 and not c.get("single")
    )


def effective_review(doc: Mapping[str, Any]) -> str:
    """``review.state`` while ``review.plan_hash`` equals the plan hash, else ``none``: an edit of a hashed
    field drops a review without a write."""
    rv = doc.get("review") or {}
    state = rv.get("state", "none")
    if state != "none" and rv.get("plan_hash") == plan_hash(doc):
        return str(state)
    return "none"


def review_view(doc: Mapping[str, Any] | None) -> dict[str, Any]:
    """The review as the service shows it: ``{state, by, at}`` with the effective state; ``by`` and ``at``
    are ``None`` while the state is ``none`` (never reviewed, or dropped by a plan edit)."""
    if doc is None:
        return {"state": "none", "by": None, "at": None}
    state = effective_review(doc)
    rv = doc.get("review") or {}
    if state == "none" or not isinstance(rv, Mapping):
        return {"state": "none", "by": None, "at": None}
    return {"state": state, "by": rv.get("by"), "at": rv.get("at")}


def summary(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Counts by status, the effective review and the hash: a pure read of a parsed file."""
    counts = dict.fromkeys(STATUSES, 0)
    for c in doc.get("clusters") or []:
        counts[c.get("status", "todo")] = counts.get(c.get("status", "todo"), 0) + 1
    return {
        "clusters": sum(counts.values()),
        "counts": counts,
        "review": effective_review(doc),
        "plan_hash": plan_hash(doc),
    }


# --------------------------------------------------------------------------- normal form


def mm_value(nm: int) -> float:
    """A length for the file: mm rounded to 1 nm."""
    return round(nm_to_mm(nm), 6)


def normalize(doc: Mapping[str, Any], static: BoardStatic | None = None) -> dict[str, Any]:
    """The writer form: keys in the order of the contract, clusters by ``(depth, order, id)``, members by id,
    regions by id, defaults filled, ``plan_hash`` set. With ``static`` the display fields (``ref``, ``label``)
    are rewritten from the board and an id that is gone is refreshed when its ref names one part."""
    validate(doc)
    d = copy.deepcopy(dict(doc))
    fresh: dict[str, str] = {}
    refs: dict[str, str] = {}
    if static is not None:
        by_ref: dict[str, list[str]] = {}
        for fp in static.footprints:
            by_ref.setdefault(fp.ref, []).append(fp.key)
            refs[fp.key] = fp.ref
        taken = {m["id"] for c in d["clusters"] for m in c["members"] if m["id"] in static.index}
        for c in d["clusters"]:
            for m in c["members"]:
                if m["id"] not in static.index and len(by_ref.get(m.get("ref", ""), [])) == 1:
                    key = by_ref[m["ref"]][0]
                    if key not in taken:  # never two members on one part: the later one keeps its old id
                        fresh[m["id"]] = key
                        taken.add(key)
    if fresh:
        for c in d["clusters"]:
            for m in c["members"]:
                m["id"] = fresh.get(m["id"], m["id"])
            if c.get("seed"):
                c["seed"]["id"] = fresh.get(c["seed"]["id"], c["seed"]["id"])
            if c.get("member_slack_mm"):
                c["member_slack_mm"] = {fresh.get(k, k): v for k, v in c["member_slack_mm"].items()}
    params = from_doc(d.get("params"))
    parents = {c["id"]: c.get("parent") for c in d["clusters"]}
    depth = _depths(parents)
    out_clusters: list[dict[str, Any]] = []
    for c in sorted(d["clusters"], key=lambda c: (depth[c["id"]], c.get("order", 0), c["id"])):
        members: list[dict[str, Any]] = []
        for m in sorted(c["members"], key=lambda m: m["id"]):
            item: dict[str, Any] = {"id": m["id"]}
            ref = refs.get(m["id"], m.get("ref"))
            if ref is not None:
                item["ref"] = ref
            for k in ("tie", "via", "reason"):
                if m.get(k) is not None:
                    item[k] = m[k]
            members.append(item)
        seed = c.get("seed")
        if seed is not None:
            seed = {"id": seed["id"]}
            if refs.get(seed["id"]) or next((m.get("ref") for m in members if m["id"] == seed["id"]), None):
                seed["ref"] = refs.get(seed["id"]) or next(m["ref"] for m in members if m["id"] == seed["id"])
        label = c.get("label", "")
        if (  # a derived label follows the board; one a planner or person wrote stays
            static is not None
            and (not label or c.get("origin", "proposer") == "proposer")
            and c["kind"] != "block"
            and seed is not None
            and static.index.get(seed["id"]) is not None
        ):
            fp = static.footprints[static.index[seed["id"]]]
            label = f"{fp.ref} {fp.field('Value') or ''}".strip()[:LABEL_MAX]
        item_c: dict[str, Any] = {
            "id": c["id"],
            "label": label,
            "parent": c.get("parent"),
            "kind": c["kind"],
            "domain": c.get("domain"),
            "seed": seed,
            "members": members,
            "region": c.get("region"),
            "order": c.get("order", 0),
            "slack_mm": c.get("slack_mm"),
        }
        ms = c.get("member_slack_mm") or {}
        if ms:
            item_c["member_slack_mm"] = {k: ms[k] for k in sorted(ms)}
        item_c["status"] = c.get("status", "todo")
        item_c["origin"] = c.get("origin", "proposer")
        if c.get("edited_by") is not None:
            item_c["edited_by"] = c["edited_by"]
        item_c["note"] = c.get("note", "")
        if c.get("single"):  # written only when set: plans without provenance stay byte-identical
            item_c["single"] = True
            item_c["single_reason"] = c.get("single_reason")
        for k in ("pattern", "channel", "placement", "ask_person"):  # written only when set, as above
            if c.get(k) is not None:
                item_c[k] = c[k]
        if c.get("layout_from") is not None:
            item_c["layout_from"] = layout_form(c["layout_from"], "layout_from")
        lost = c.get("ties_lost") or []
        if lost:
            item_c["ties_lost"] = [
                {k: t[k] for k in TIE_LOST_KEYS if t.get(k) is not None}
                for t in sorted(lost, key=lambda t: t["id"])
            ]
        out_clusters.append(item_c)
    regions = sorted(d.get("regions") or [], key=lambda r: r["id"])
    out_regions: list[dict[str, Any]] = []
    for r in regions:
        item_r: dict[str, Any] = {"id": r["id"], "domain": r.get("domain")}
        for k in ("polygon_mm", "edge_band"):
            if k in r:
                item_r[k] = r[k]
        out_regions.append(item_r)
    rv = d.get("review") or {}
    out: dict[str, Any] = {
        "schema": SCHEMA,
        "board": {"file": d["board"]["file"], "static_hash": d["board"].get("static_hash")},
        "intent_hash": d.get("intent_hash"),
        "params": params.to_doc(),
        "clusters": out_clusters,
        "regions": out_regions,
        "review": {
            "state": rv.get("state", "none"),
            "by": rv.get("by"),
            "at": rv.get("at"),
            "plan_hash": rv.get("plan_hash"),
        },
        "changed": d.get("changed") or {"by": "proposer", "at": None, "tool": "propose_assembly"},
    }
    out["plan_hash"] = plan_hash(out)
    if d.get("progress") is not None:
        out["progress"] = d["progress"]
    if d.get("unassigned_ok"):
        out["unassigned_ok"] = [
            {k: u[k] for k in ("id", "ref", "reason") if u.get(k) is not None}
            for u in sorted(d["unassigned_ok"], key=lambda u: u["id"])
        ]
        for u in out["unassigned_ok"]:
            if static is not None and u["id"] in refs:
                u["ref"] = refs[u["id"]]
    return out


# --------------------------------------------------------------------------- loaded plan


@dataclass(frozen=True, slots=True)
class Member:
    id: str
    ref: str | None
    tie: str | None
    via: str | None
    row: int | None
    """Footprint row, ``None`` when the member no longer resolves."""


@dataclass(frozen=True, slots=True)
class LayoutFrom:
    """``layout_from`` of a cluster: the source cluster, the rotation (degrees) and mirror (``none``, ``x``,
    ``y``) of its arrangement, and how the counterparts are found (``sheet``, or ``offset`` reference
    numbers)."""

    cluster: str
    rot_deg: int = 0
    mirror: str = "none"
    by: str = "sheet"
    offset: int = 0


@dataclass(frozen=True, slots=True)
class Cluster:
    id: str
    label: str
    parent: str | None
    kind: str
    domain: str | None
    seed: str | None
    members: tuple[Member, ...]
    region: str | None
    order: int
    slack_nm: int | None
    member_slack_nm: tuple[tuple[str, int | None], ...]
    status: str
    origin: str
    note: str
    depth: int
    children: tuple[str, ...]
    pattern: str | None = None
    """The ``layout_patterns`` entry this cluster is a channel of."""
    channel: str | None = None
    placement: str | None = None
    """Own ``placement`` (``ai``, ``person``, ``person_inside``); ``None`` inherits."""
    ask_person: bool | None = None
    """Own ``ask_person`` (the run stops at this cluster's floor step for a person); ``None`` inherits."""
    layout_from: LayoutFrom | None = None
    """Take the arrangement of the members from another cluster (a search restriction, no score term)."""

    @property
    def rows(self) -> tuple[int, ...]:
        return tuple(m.row for m in self.members if m.row is not None)


@dataclass(frozen=True, slots=True)
class Plan:
    doc: Mapping[str, Any]
    params: Params
    clusters: tuple[Cluster, ...]
    """Sorted by ``(depth, order, id)``."""
    regions: tuple[Mapping[str, Any], ...]
    plan_hash: str
    review: str
    """Effective review state."""
    loose: tuple[int, ...]
    """Footprint rows in no cluster."""
    warnings: tuple[tuple[str, str], ...]
    """``(code, detail)`` sorted."""
    slack_table: Mapping[int, int]
    """Row to its effective slack in nm (before the stage multiplier)."""
    cluster_region: Mapping[str, str] = field(default_factory=lambda: {})
    """Cluster id to the region in effect: its own, else the nearest ancestor's (clusters with one only)."""
    row_region: Mapping[int, str] = field(default_factory=lambda: {})
    """Member row to the region in effect for its cluster (rows with one only)."""
    cluster_placement: Mapping[str, str] = field(default_factory=lambda: {})
    """Cluster id to the placement in effect (own, else the nearest ancestor's, else ``ai``)."""
    cluster_ask_person: Mapping[str, bool] = field(default_factory=lambda: {})
    """Cluster id to the ``ask_person`` in effect (own, else the nearest ancestor's, else false)."""

    def ask_person_of(self, cid: str) -> bool:
        """Whether the run stops at cluster ``cid``'s floor step: own value, else the nearest ancestor's."""
        return self.cluster_ask_person.get(cid, False)

    def ask_person_active(self, cid: str) -> bool:
        """``ask_person`` in effect and not ignored (a hand group already waits at its hand card)."""
        return self.ask_person_of(cid) and self.placement_of(cid) == "ai"

    def placement_of(self, cid: str) -> str:
        """Who places cluster ``cid``: own value, else the nearest ancestor's, else ``ai``."""
        return self.cluster_placement.get(cid, "ai")

    def region_of(self, cid: str) -> str | None:
        """The region that holds cluster ``cid``: its own, else the nearest ancestor's."""
        return self.cluster_region.get(cid)

    def cluster(self, cid: str) -> Cluster | None:
        for c in self.clusters:
            if c.id == cid:
                return c
        return None

    def slack_nm(self, row: int, stage: str) -> int | None:
        """Tether radius of ``row`` in ``stage`` (int nm); ``None`` for ``refine`` (no tether) or a row
        in no cluster."""
        if stage == "refine" or row not in self.slack_table:
            return None
        return div_round(self.slack_table[row] * self.params.permille(stage), 1000)


def _layout_of(v: Any) -> LayoutFrom | None:
    if v is None:
        return None
    f = layout_form(v, "layout_from")
    return LayoutFrom(f["cluster"], f["rot_deg"], f["mirror"], f["by"], f.get("offset", 0))


def load_plan(
    doc: Mapping[str, Any],
    static: BoardStatic,
    intent: Mapping[str, Any],
    *,
    board_file: str | None = None,
) -> Plan:
    """Validate ``doc`` and resolve its members on ``static`` (identity: id, then unique ref)."""
    params = validate(doc)
    if board_file is not None and doc["board"]["file"] != board_file:
        raise PlanError(
            "plan_board_mismatch", "board.file", f"plan is for {doc['board']['file']}, not {board_file}"
        )
    parents = {c["id"]: c.get("parent") for c in doc["clusters"]}
    depth = _depths(parents)
    kids: dict[str, list[str]] = {cid: [] for cid in parents}
    for c in sorted(doc["clusters"], key=lambda c: (c.get("order", 0), c["id"])):
        if c.get("parent") is not None:
            kids[c["parent"]].append(c["id"])
    warnings: list[tuple[str, str]] = []
    resolved: dict[str, tuple[int | None, str | None]] = {}
    # footprint row -> the member that holds it: members found by id first, then by ref in document order
    claimed: dict[int, str] = {
        row: m["id"]
        for c in doc["clusters"]
        for m in c["members"]
        if (row := static.index.get(m["id"])) is not None
    }
    for c in doc["clusters"]:
        for m in c["members"]:
            row = static.index.get(m["id"])
            if row is None:
                if m.get("ref"):
                    row = resolve_token(static, intent, m["ref"])
                if row is not None and row in claimed:
                    # the part already belongs to a member (by id, or an earlier stale id by ref): this one
                    # stays unresolved instead of the plan failing to load
                    warnings.append(
                        (
                            "duplicate_member",
                            f"{m['id']} -> {static.footprints[row].key}, held by {claimed[row]}",
                        )
                    )
                    row = None
                elif row is not None:
                    warnings.append(("resolved_by_ref", f"{m['id']} -> {static.footprints[row].key}"))
                    claimed[row] = m["id"]
                else:
                    warnings.append(("unresolved_member", m["id"]))
            resolved[m["id"]] = (row, m.get("ref"))
    loose = tuple(r for r in range(len(static.footprints)) if r not in claimed)
    stored = doc["board"].get("static_hash")
    if loose and stored is not None and stored != static_hash(static):
        warnings.append(("new_parts", str(len(loose))))
    clusters: list[Cluster] = []
    for c in doc["clusters"]:
        members = tuple(
            Member(m["id"], m.get("ref"), m.get("tie"), m.get("via"), resolved[m["id"]][0])
            for m in sorted(c["members"], key=lambda m: m["id"])
        )
        ms = tuple(sorted((k, _nm(v)) for k, v in (c.get("member_slack_mm") or {}).items()))
        clusters.append(
            Cluster(
                id=c["id"],
                label=c.get("label", ""),
                parent=c.get("parent"),
                kind=c["kind"],
                domain=c.get("domain"),
                seed=None if c.get("seed") is None else c["seed"]["id"],
                members=members,
                region=c.get("region"),
                order=c.get("order", 0),
                slack_nm=_nm(c.get("slack_mm")),
                member_slack_nm=ms,
                status=c.get("status", "todo"),
                origin=c.get("origin", "proposer"),
                note=c.get("note", ""),
                depth=depth[c["id"]],
                children=tuple(kids[c["id"]]),
                pattern=c.get("pattern"),
                channel=c.get("channel"),
                placement=c.get("placement"),
                ask_person=c.get("ask_person"),
                layout_from=_layout_of(c.get("layout_from")),
            )
        )
    clusters.sort(key=lambda c: (c.depth, c.order, c.id))
    by_id = {c.id: c for c in clusters}
    table: dict[int, int] = {}
    for c in clusters:
        for m in c.members:
            if m.row is None:
                continue
            value = c.slack_nm if c.slack_nm is not None else params.slack_nm
            cur: Cluster | None = c
            while cur is not None:  # nearest cluster on the path to the root that sets the member
                hit = dict(cur.member_slack_nm).get(m.id)
                if hit is not None:
                    value = hit
                    break
                cur = by_id.get(cur.parent) if cur.parent else None
            table[m.row] = value
    cluster_region: dict[str, str] = {}
    for c in clusters:  # by depth: a parent is resolved before its children
        rid = c.region if c.region is not None else (cluster_region.get(c.parent) if c.parent else None)
        if rid is not None:
            cluster_region[c.id] = rid
    cluster_placement: dict[str, str] = {}
    for c in clusters:  # by depth: a parent is resolved before its children
        cluster_placement[c.id] = c.placement or (cluster_placement.get(c.parent, "ai") if c.parent else "ai")
    cluster_ask: dict[str, bool] = {}
    for c in clusters:  # by depth: a parent is resolved before its children
        cluster_ask[c.id] = (
            c.ask_person
            if c.ask_person is not None
            else (cluster_ask.get(c.parent, False) if c.parent else False)
        )
    row_region = {
        m.row: cluster_region[c.id]
        for c in clusters
        if c.id in cluster_region
        for m in c.members
        if m.row is not None
    }
    return Plan(
        doc=doc,
        params=params,
        clusters=tuple(clusters),
        regions=tuple(sorted(doc.get("regions") or [], key=lambda r: r["id"])),
        plan_hash=plan_hash(doc),
        review=effective_review(doc),
        loose=loose,
        warnings=tuple(sorted(warnings)),
        slack_table=table,
        cluster_region=cluster_region,
        row_region=row_region,
        cluster_placement=cluster_placement,
        cluster_ask_person=cluster_ask,
    )
