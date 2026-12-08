# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
"""The plan check a planner runs before it proposes: numbers and warnings per group, never a gate. Pure.

Input is a planner spec (the ``start: planner`` format, checked and filled as ``propose_assembly`` would) or
a plan document, the netlist graph (``graph.py``) and the board box. Per group: members (own and in all),
body area against the board or the group's region, internal net weight against the cut, members tied more
strongly to another group (``misplaced``), dependents a group holds apart from their master (``apart``),
depth, a leaf with a lone part, and whether staging is likely to split it, by the reasoning the proposer
and the runner use (a leaf of more than ``split.start_parts`` parts, or a body wider than
``split.max_body_share`` of the outline's shorter side, or larger than its region). Plan-wide: unassigned
parts, the total cut, the deepest chains. All thresholds are heuristics.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import isqrt
from typing import Any, Final, cast

from copperlint.core.model import BoardStatic
from copperlint.core.units import mm_to_nm
from copperlint.intent.assembly import author as au
from copperlint.intent.assembly import model
from copperlint.intent.assembly.graph import Graph, mm2, natural, w_out
from copperlint.intent.assembly.params import ParamError, Params, from_doc
from copperlint.rules.tokens import resolve

SCHEMA: Final = "copperlint/plancheck@0"
DEEP: Final = 4
"""(heuristic) A group this deep or deeper is flagged: nest only where the function needs it."""
MISPLACED_MIN: Final = 1000
"""(heuristic) Least weight (milli-nets) to another group before a part counts as maybe misplaced."""
SHOWN: Final = 8
"""Examples listed per warning code."""
UNASSIGNED_SHOWN: Final = 40

Box = tuple[int, int, int, int]


@dataclass
class _Grp:
    id: str
    parent: str | None
    own: list[int] = field(default_factory=lambda: [])
    children: list[str] = field(default_factory=lambda: [])
    single: bool = False
    region: str | None = None


@dataclass
class _Plan:
    groups: dict[str, _Grp]
    order: list[str]
    """Depth-first, the plan's order."""
    ok: set[int]
    regions: list[Any]
    errors: list[dict[str, str]] = field(default_factory=lambda: [])
    filled: dict[str, int] | None = None
    params: Params | None = None
    """The plan's own params (a document's, or a spec's merged over the defaults); ``None``: not given."""


# --------------------------------------------------------------------------- reading a plan


def _from_doc(doc: Mapping[str, Any], static: BoardStatic) -> _Plan:
    idx = static.index
    groups: dict[str, _Grp] = {}
    raw = [c for c in doc.get("clusters") or () if isinstance(c, Mapping)]
    raw_c = cast(list[Mapping[str, Any]], raw)
    for c in raw_c:
        g = _Grp(str(c.get("id")), c.get("parent"), single=bool(c.get("single")), region=c.get("region"))
        for m in c.get("members") or ():
            r = idx.get(str(m.get("id"))) if isinstance(m, Mapping) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            if r is not None:
                g.own.append(r)
        groups[g.id] = g
    orders = {str(c.get("id")): (int(c.get("order") or 0), str(c.get("id"))) for c in raw_c}
    for gid in sorted(groups, key=lambda k: orders[k]):
        p = groups[gid].parent
        if p is not None and p in groups:
            groups[p].children.append(gid)
    ok = {
        r
        for u in doc.get("unassigned_ok") or ()
        if isinstance(u, Mapping) and (r := idx.get(str(u.get("id")))) is not None  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    }
    roots = sorted(
        (g for g in groups.values() if g.parent is None or g.parent not in groups), key=lambda g: orders[g.id]
    )
    params: Params | None = None
    if doc.get("params") is not None:
        try:
            params = from_doc(doc.get("params"))
        except ParamError:
            params = None
    return _Plan(
        groups, _dfs(groups, [g.id for g in roots]), ok, list(doc.get("regions") or []), params=params
    )


def _dfs(groups: Mapping[str, _Grp], roots: Sequence[str]) -> list[str]:
    out: list[str] = []
    stack = list(reversed(roots))
    seen: set[str] = set()
    while stack:
        gid = stack.pop()
        if gid in seen:
            continue
        seen.add(gid)
        out.append(gid)
        stack.extend(reversed(groups[gid].children))
    return out


def _list(v: Any) -> list[Any]:
    return cast(list[Any], v) if isinstance(v, list) else []


def _lenient(spec: Mapping[str, Any], static: BoardStatic, intent: Mapping[str, Any]) -> _Plan:
    """A spec with errors read as far as it goes: unknown names, second claims, values of the wrong type
    and bad ids are skipped (a bad id gets a generated one); the author's limits on groups, part names and
    depth hold here too."""
    groups: dict[str, _Grp] = {}
    claimed: set[int] = set()
    tokens = 0

    class _Stop(Exception):
        pass

    def row(tok: Any) -> int | None:
        nonlocal tokens
        tokens += 1
        if tokens > au.MAX_TOKENS:
            raise _Stop
        if isinstance(tok, Mapping):
            m = cast(Mapping[str, Any], tok)
            tok = m.get("ref") or m.get("id")
        if not isinstance(tok, str) or not tok or len(tok) > au.TOKEN_MAX:
            return None
        r = resolve(static, intent, tok).row
        if r is None or r in claimed:
            return None
        claimed.add(r)
        return r

    def walk(raw: Any, parent: str | None, n: int, depth: int) -> str | None:
        if not isinstance(raw, Mapping) or depth > model.MAX_DEPTH:
            return None
        if len(groups) >= au.MAX_GROUPS:
            raise _Stop
        m = cast(Mapping[str, Any], raw)
        gid = m.get("id")
        if not isinstance(gid, str) or not model.ID_RE.match(gid) or gid in groups:
            gid, k = f"{parent or 'group'}.{n}"[:40], 2
            while gid in groups:
                gid, k = f"{parent or 'group'}.{n}-{k}"[:44], k + 1
        region = m.get("region")
        g = _Grp(
            gid, parent, single=bool(m.get("single")), region=region if isinstance(region, str) else None
        )
        groups[gid] = g
        for t in _list(m.get("members")):
            r = row(t)
            if r is not None:
                g.own.append(r)
        for j, k in enumerate(_list(m.get("children"))):
            cid = walk(k, gid, j, depth + 1)
            if cid is not None:
                g.children.append(cid)
        return gid

    roots: list[str] = []
    ok: set[int] = set()
    try:
        for i, raw in enumerate(_list(spec.get("groups"))):
            x = walk(raw, None, i, 0)
            if x is not None:
                roots.append(x)
        ok_raw = spec.get("unassigned_ok")
        if isinstance(ok_raw, Mapping):
            ok_raw = list(cast(Mapping[str, Any], ok_raw))
        ok = {r for u in _list(ok_raw) if (r := row(u)) is not None}
    except _Stop:
        pass
    return _Plan(groups, _dfs(groups, roots), ok, _list(spec.get("regions")))


def _too_big(spec: Any) -> bool:
    """An object spec larger than the text limit (the same bound as a YAML spec)."""
    if isinstance(spec, str):
        return False
    try:
        return len(json.dumps(spec, default=str)) > au.SPEC_TEXT_MAX
    except (TypeError, ValueError, RecursionError):
        return True


def read_plan(
    static: BoardStatic,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any],
    params: Params,
    *,
    spec: Any = None,
    doc: Mapping[str, Any] | None = None,
    fill: bool = True,
    held: frozenset[int] = frozenset(),
) -> _Plan:
    """The groups of a spec (checked and, with ``fill``, filled as ``propose_assembly`` would, with the
    held rows it passes; a spec with errors is read leniently and its errors kept, unless the check stopped
    at a limit) or of a plan document."""
    if doc is not None:
        return _from_doc(doc, static)
    if _too_big(spec):
        msg = f"the plan spec is larger than {au.SPEC_TEXT_MAX} characters"
        return _Plan({}, [], set(), [], errors=[{"path": "plan", "code": "invalid_plan", "message": msg}])
    try:
        sp = au.parse(spec)
    except au.SpecError as exc:
        return _Plan({}, [], set(), [], errors=exc.errors)
    try:
        res = au.author(
            sp, static, facts, intent, params, board_file="check", actor="check", fill=fill, held=held
        )
    except au.SpecError as exc:
        if exc.stopped:  # a spec past the limits: its errors only
            return _Plan({}, [], set(), [], errors=exc.errors)
        plan = _lenient(sp, static, intent)
        plan.errors = exc.errors
        return plan
    plan = _from_doc(res.doc, static)
    plan.filled = dict(res.filled)
    return plan


def _num(v: Any) -> int | None:
    """Millimetres as nanometres, or ``None`` for a value that is not a finite number."""
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or abs(v) > 1e6:
        return None
    return mm_to_nm(float(v))


def _region_area(r: Any, box: Box | None) -> int | None:
    """Area of a region (polygon or edge band); ``None`` when its shape is not well formed."""
    if not isinstance(r, Mapping):
        return None
    reg = cast(Mapping[str, Any], r)
    if "polygon_mm" in reg:
        pts: list[tuple[int, int]] = []
        for p in _list(reg["polygon_mm"]):
            xy = _list(p)
            x, y = (_num(xy[0]), _num(xy[1])) if len(xy) == 2 else (None, None)
            if x is None or y is None:
                return None
            pts.append((x, y))
        if len(pts) < 3:
            return None
        s = sum(
            pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
            for i in range(len(pts))
        )
        return abs(s) // 2 or None
    band = reg.get("edge_band")
    if isinstance(band, Mapping) and box is not None:
        b = cast(Mapping[str, Any], band)
        d = _num(b.get("depth_mm"))
        if d is None or d <= 0 or b.get("edge") not in ("N", "S", "E", "W"):
            return None
        side = box[2] - box[0] if b.get("edge") in ("N", "S") else box[3] - box[1]
        return d * side
    return None


# --------------------------------------------------------------------------- the check


def check_plan(
    g: Graph,
    static: BoardStatic,
    params: Params,
    plan: _Plan,
    box: Box | None = None,
) -> dict[str, Any]:
    """Numbers and warnings for ``plan`` (``read_plan``). Output: ``{schema, weighting, board, totals,
    warnings: [{code, n, first}], deepest, unassigned, groups: [row per group, plan order]}``."""
    fps = static.footprints
    G = plan.groups
    depth: dict[str, int] = {}
    for gid in plan.order:
        p = G[gid].parent
        depth[gid] = 1 if p is None or p not in depth else depth[p] + 1
    home: dict[int, str] = {}
    for gid in plan.order:
        for r in G[gid].own:
            home.setdefault(r, gid)
    chain: dict[str, tuple[str, ...]] = {}
    for gid in plan.order:
        p = G[gid].parent
        chain[gid] = (gid, *(chain[p] if p is not None and p in chain else ()))
    sub: dict[str, set[int]] = {}
    for gid in reversed(plan.order):
        s = set(G[gid].own)
        for c in G[gid].children:
            s |= sub.get(c, set())
        sub[gid] = s

    internal = dict.fromkeys(plan.order, 0)
    cut = dict.fromkeys(plan.order, 0)
    total = cut_leaf = cut_root = 0
    nbr: dict[int, dict[str | None, int]] = {}
    for (a, b), w in g.edges.items():
        total += w
        ha, hb = home.get(a), home.get(b)
        ca = chain[ha] if ha is not None else ()
        cb = chain[hb] if hb is not None else ()
        for x in set(ca) & set(cb):
            internal[x] += w
        for x in set(ca) ^ set(cb):
            cut[x] += w
        if ha is None and hb is None:  # two loose parts: no group boundary is cut
            pass
        elif ha != hb:
            cut_leaf += w
            if (ca[-1] if ca else None) != (cb[-1] if cb else None):
                cut_root += w
        nbr.setdefault(a, {})[hb] = nbr.get(a, {}).get(hb, 0) + w
        nbr.setdefault(b, {})[ha] = nbr.get(b, {}).get(ha, 0) + w

    def related(x: str, y: str) -> bool:
        return x in chain[y] or y in chain[x]

    flags: dict[str, list[str]] = {gid: [] for gid in plan.order}
    notes: dict[str, dict[str, list[str]]] = {gid: {} for gid in plan.order}
    warn: dict[str, list[str]] = {}

    def add(code: str, gid: str | None, text: str) -> None:
        warn.setdefault(code, []).append(text)
        if gid is not None:
            notes[gid].setdefault(code, []).append(text)

    # dependents away from their master (a low-confidence guess is only counted)
    above = apart_low = 0
    apart_rows: set[int] = set()
    for s, d in sorted(g.deps.items(), key=lambda kv: natural(fps[kv[0]].ref)):
        hs, hm = home.get(s), home.get(d.master)
        if hs is None or hm is None or hs == hm:
            continue
        if hs in chain[hm]:
            above += 1  # left on a block above its master's group: the fill or the fill stage takes it
            continue
        if any((ha := home.get(a)) is not None and (ha == hs or hs in chain[ha]) for a in d.alts):
            continue
        apart_rows.add(s)
        if d.conf == "low":
            apart_low += 1
            continue
        add("apart", hs, f"{fps[s].ref}->{fps[d.master].ref}@{hm} ({d.why}, {d.conf})")

    # parts tied more strongly to another group
    for r in sorted(home, key=lambda r: natural(fps[r].ref)):
        if r in apart_rows:
            continue
        h = home[r]
        if G[h].single:  # a deliberate anchor: its nets go everywhere
            continue
        ws = nbr.get(r, {})
        own = ws.get(h, 0)
        others = sorted((-w, k) for k, w in ws.items() if k is not None and k != h and not related(h, k))
        if others and -others[0][0] > own and -others[0][0] >= MISPLACED_MIN:
            add("misplaced", h, f"{fps[r].ref}->{others[0][1]} {w_out(-others[0][0])}>{w_out(own)}")

    box_area = (box[2] - box[0]) * (box[3] - box[1]) if box is not None else None
    short = min(box[2] - box[0], box[3] - box[1]) if box is not None else None
    regions = {str(r.get("id")): r for r in plan.regions if isinstance(r, Mapping)}
    rows: list[dict[str, Any]] = []
    for gid in plan.order:
        grp = G[gid]
        rows_all = sub[gid]
        area = sum(g.nodes[r].area_nm2 for r in rows_all)
        body = area * params.area_factor_permille // 1000
        row: dict[str, Any] = {
            "id": gid,
            "d": depth[gid],
            "n": len(grp.own),
            "all": len(rows_all),
            "mm2": mm2(area),
        }
        reg = regions.get(grp.region) if isinstance(grp.region, str) else None
        ref_area = _region_area(reg, box) if reg is not None else box_area
        if ref_area:
            row["pct"] = round(100 * body / ref_area, 1)
        if internal[gid] or cut[gid]:
            row["in"], row["cut"] = w_out(internal[gid]), w_out(cut[gid])
        f = flags[gid]
        leaf = not grp.children
        if leaf and len(rows_all) > params.split_start_parts:
            f.append(f"split:parts>{params.split_start_parts}")
        if short is not None and len(rows_all) >= 2:
            width = isqrt(body)
            if width * 1000 > params.split_max_body_share_permille * short:
                f.append("split:wide")
        if reg is not None and ref_area and body > ref_area:
            f.append("split:over_region")
        if leaf and len(grp.own) == 1 and not grp.single:
            f.append("lone")
        if depth[gid] >= DEEP:
            f.append("deep")
        masters = sum(1 for r in rows_all if g.tree.get(r) == r)
        if masters >= 2 and cut[gid] > internal[gid] and depth[gid] > 1:
            f.append("cut>in")
        for x in f:
            code = x.split(":", 1)[0] if x.startswith("split") else x
            add(code if code != "split" else "split_likely", None, f"{gid} {x}" if code == "split" else gid)
        if f:
            row["flags"] = f
        for code, items in notes[gid].items():
            row[code] = items[:6] + ([f"+{len(items) - 6}"] if len(items) > 6 else [])
        rows.append(row)

    named = set(home) | plan.ok
    unassigned = sorted((fps[r].ref for r in range(len(fps)) if r not in named), key=natural)
    if unassigned:
        warn["unassigned"] = unassigned
    chains = sorted((chain[gid] for gid in plan.order if not G[gid].children), key=lambda c: (-len(c), c))[:3]
    order = ["split_likely", "apart", "misplaced", "lone", "deep", "cut>in", "unassigned"]
    out: dict[str, Any] = {
        "schema": SCHEMA,
        "board": {}
        if box is None
        else {"w_mm": round((box[2] - box[0]) / 1e6, 1), "h_mm": round((box[3] - box[1]) / 1e6, 1)},
        "totals": {
            "groups": len(plan.order),
            "leaves": sum(1 for gid in plan.order if not G[gid].children),
            "max_depth": max(depth.values(), default=0),
            "parts": len(fps),
            "named": len(home),
            "unassigned": len(unassigned),
            "weight": w_out(total),
            "cut_leaf": w_out(cut_leaf),
            "cut_root": w_out(cut_root),
            "dependents_above": above,
            "apart_low": apart_low,
        },
        "warnings": [{"code": c, "n": len(warn[c]), "first": warn[c][:SHOWN]} for c in order if c in warn],
        "deepest": [" > ".join(reversed(c)) for c in chains if len(c) > 1],
        "unassigned": unassigned[:UNASSIGNED_SHOWN],
        "groups": rows,
    }
    if box_area:
        named_area = sum(g.nodes[r].area_nm2 for r in home) * params.area_factor_permille // 1000
        out["totals"]["fill_pct"] = round(100 * named_area / box_area, 1)
    if plan.filled is not None:
        out["filled"] = plan.filled
    if plan.errors:
        out["spec_errors"] = plan.errors[:10]
        out["spec_errors_n"] = len(plan.errors)
    return out
