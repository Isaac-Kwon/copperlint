# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
"""The plan check a planner runs before it proposes: numbers and warnings per group, never a gate. Pure.

Input is a planner spec (the ``start: planner`` format, checked and filled as ``propose_assembly`` would) or
a plan document, the netlist graph (``graph.py``) and the board box. Per group: members (own and in all),
body area against the board or the group's region, internal net weight against the cut, members tied more
strongly to another group (``misplaced``, by cause), dependents a group holds apart from their master
(``apart``), depth, a leaf with a lone part, and size flags that follow how the runner builds a plan: every
leaf is staged from scratch as one body (``parts>N``: more parts than the proposer puts in one leaf), every
block is staged from its children's bodies and its own parts as one body (``own>N``: more own parts, outside
any leaf, than the proposer leaves in a block before it splits one), and every root is placed on the board
as one rigid body (``wide``: wider than ``split.max_body_share`` of the outline's shorter side; nothing
splits by itself, a step that finds no site asks, and its ``split`` answer halves a leaf or dissolves a
block). Plan-wide: unassigned parts, the total cut, the deepest chains, the limits used, per region the body
area of every group in it against the region (``over_region`` on the sum), and the planner's ``assume:``,
``ask:`` and ``change:`` notes (every marker in a note starts a new item, wherever it stands).

Nothing here reads part positions: the graph is the netlist, the intent and the footprints' own geometry.
Only ``pct``, ``fill_pct`` and ``wide`` use the board outline's box (the head's ``board`` says so). All
thresholds are heuristics.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import isqrt
from typing import Any, Final, cast

from copperlint.core.model import BoardStatic
from copperlint.core.units import mm_to_nm
from copperlint.intent.assembly import author as au
from copperlint.intent.assembly import mirror, model
from copperlint.intent.assembly import regions as rg
from copperlint.intent.assembly.graph import Graph, block_rows, mm2, natural, w_out
from copperlint.intent.assembly.params import ParamError, Params, from_doc
from copperlint.intent.assembly.propose import block_own_parts
from copperlint.rules.tokens import resolve

SCHEMA: Final = "copperlint/plancheck@0"
DEEP: Final = 4
"""(heuristic) A group this deep or deeper is flagged: nest only where the function needs it."""
MISPLACED_MIN: Final = 1000
"""(heuristic) Least weight (milli-nets) to another group before a part counts as maybe misplaced."""
SHOWN: Final = 8
"""Examples listed per warning code."""
UNASSIGNED_SHOWN: Final = 40
MISPLACED_KINDS: Final = ("sibling", "tie", "mirror", "shared", "acknowledged")
"""Causes of a ``misplaced`` part that are not a warning: the other group is a sibling under the same
parent; the weights are equal; the pull comes from the part's twin (same value and footprint) in the other
group; a second group pulls about as hard (a shared part); or the planner gave a reason (a member
``reason``, or an ``ack: <ref> <reason>`` line in the group's ``note``). Sibling, mirror and shared need
the part to be tied to its own group too (``OWN_MIN``): a part with no tie to its group stays a warning,
except the only master (IC, connector) of a leaf pulled by a sibling: the leaf is built around it, so it
has no other part to be tied to."""
OWN_MIN_SHARE: Final = 500
"""(heuristic) Own-group weight, as a share (permille) of the outside weight, that is enough for a
sibling, mirror or shared cause; ``MISPLACED_MIN`` alone is also enough."""
NOTE_TAGS: Final = ("assume", "ask", "change")
"""Markers collected from group notes: an assumption made, a question for a person, a change the planner
cannot make itself (a missing part). With ``ack`` they are read anywhere in a note: each marker starts an
item that runs to the next marker, a ``;`` or a line end."""
_MARKER: Final = re.compile(r"(?i)\b(assume|ask|change|ack):")

Box = tuple[int, int, int, int]


@dataclass
class _Grp:
    id: str
    parent: str | None
    own: list[int] = field(default_factory=lambda: [])
    children: list[str] = field(default_factory=lambda: [])
    single: bool = False
    region: str | None = None
    reasons: dict[int, str] = field(default_factory=lambda: {})
    note: str = ""
    placement: str | None = None
    """Own ``placement`` of a plan document's cluster (``None``: inherits; a spec has none)."""
    layout: dict[str, Any] | None = None
    """Own ``layout_from`` of a plan document's cluster (normal form), when valid."""


@dataclass
class _Plan:
    groups: dict[str, _Grp]
    order: list[str]
    """Depth-first, the plan's order."""
    ok: set[int]
    regions: list[Any]
    errors: list[dict[str, str]] = field(default_factory=lambda: [])
    filled: dict[str, int] | None = None
    stopped: bool = False
    """The spec check stopped at its error cap: there are more errors than ``errors``."""
    params: Params | None = None
    """The plan's own params (a document's, or a spec's merged over the defaults); ``None``: not given."""


# --------------------------------------------------------------------------- reading a plan


def note_items(note: str) -> list[tuple[str, str]]:
    """``(marker, text)`` of every ``assume:``, ``ask:``, ``change:`` and ``ack:`` in ``note``, in order:
    the text runs to the next marker, a ``;`` or a line end (a folded YAML note is one line)."""
    out: list[tuple[str, str]] = []
    hits = list(_MARKER.finditer(note or ""))
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(note)
        text = re.split(r"[;\n]", note[m.end() : end], maxsplit=1)[0].strip()
        if text:
            out.append((m.group(1).lower(), text))
    return out


def _layout(v: Any) -> dict[str, Any] | None:
    if v is None:
        return None
    try:
        return model.layout_form(v, "layout_from")
    except model.PlanError:
        return None


def layout_pairs(static: BoardStatic, source_rows: Sequence[int], lay: Mapping[str, Any]) -> dict[int, int]:
    """Source row to counterpart row for a ``layout_from`` (``lay`` in normal form): the same symbol in other
    sheet instance, or the reference number plus the offset. A part without exactly one counterpart is left
    out."""
    by = "offset" if lay.get("by") == "offset" else "sheet"
    return mirror.counterparts(static, list(source_rows), by=by, offset=int(lay.get("offset") or 0)).pairs


def _from_doc(doc: Mapping[str, Any], static: BoardStatic) -> _Plan:
    idx = static.index
    groups: dict[str, _Grp] = {}
    raw = [c for c in doc.get("clusters") or () if isinstance(c, Mapping)]
    raw_c = cast(list[Mapping[str, Any]], raw)
    for c in raw_c:
        note = c.get("note")
        g = _Grp(
            str(c.get("id")),
            c.get("parent"),
            single=bool(c.get("single")),
            region=c.get("region"),
            note=note if isinstance(note, str) else "",
            placement=c.get("placement") if c.get("placement") in model.PLACEMENTS else None,
            layout=_layout(c.get("layout_from")),
        )
        for m in c.get("members") or ():
            r = idx.get(str(m.get("id"))) if isinstance(m, Mapping) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            if r is not None:
                g.own.append(r)
                why = m.get("reason")  # pyright: ignore[reportUnknownMemberType]
                if isinstance(why, str) and why:
                    g.reasons[r] = why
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


def _lenient(
    spec: Mapping[str, Any], static: BoardStatic, intent: Mapping[str, Any], outline: rg.Box | None = None
) -> _Plan:
    """A spec with errors read as far as it goes: mirrors expanded as far as they map, unknown names, second
    claims, values of the wrong type and bad ids skipped (a bad id gets a generated one); the author's limits
    on groups, part names and depth hold here too."""
    groups: dict[str, _Grp] = {}
    claimed: set[int] = set()
    tokens = 0

    class _Stop(Exception):
        pass

    def row(tok: Any, reasons: dict[int, str] | None = None) -> int | None:
        nonlocal tokens
        tokens += 1
        if tokens > au.MAX_TOKENS:
            raise _Stop
        why: Any = None
        if isinstance(tok, Mapping):
            m = cast(Mapping[str, Any], tok)
            tok, why = m.get("ref") or m.get("id"), m.get("reason")
        if not isinstance(tok, str) or not tok or len(tok) > au.TOKEN_MAX:
            return None
        r = resolve(static, intent, tok).row
        if r is None or r in claimed:
            return None
        claimed.add(r)
        if reasons is not None and isinstance(why, str) and why:
            reasons[r] = why[: model.TEXT_MAX]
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
        region, note = m.get("region"), m.get("note")
        g = _Grp(
            gid,
            parent,
            single=bool(m.get("single")),
            region=region if isinstance(region, str) else None,
            note=note[: model.NOTE_MAX] if isinstance(note, str) else "",
        )
        groups[gid] = g
        for t in _list(m.get("members")):
            r = row(t, g.reasons)
            if r is not None:
                g.own.append(r)
        for j, k in enumerate(_list(m.get("children"))):
            cid = walk(k, gid, j, depth + 1)
            if cid is not None:
                g.children.append(cid)
        return gid

    class _Quiet:  # mirror expansion without its reports (the author's errors are kept), on the same budget
        def err(self, path: str, message: str, code: str = "invalid_plan") -> None:
            pass

        def warn(self, code: str, detail: str) -> None:
            pass

        def tick(self, path: str) -> None:
            nonlocal tokens
            tokens += 1
            if tokens > au.MAX_TOKENS:
                raise _Stop

    roots: list[str] = []
    ok: set[int] = set()
    raw_groups = _list(spec.get("groups"))
    try:
        raw_groups = mirror.expand(raw_groups, static, intent, _Quiet()).groups
    except _Stop:
        tokens = 0  # read the groups as written
    try:
        for i, raw in enumerate(raw_groups):
            x = walk(raw, None, i, 0)
            if x is not None:
                roots.append(x)
        ok_raw = spec.get("unassigned_ok")
        if isinstance(ok_raw, Mapping):
            ok_raw = list(cast(Mapping[str, Any], ok_raw))
        ok = {r for u in _list(ok_raw) if (r := row(u)) is not None}
    except _Stop:
        pass
    regions = rg.expand(spec.get("regions"), outline, lambda path, message: None)
    return _Plan(groups, _dfs(groups, roots), ok, regions)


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
    fill: bool | str = True,
    held: frozenset[int] = frozenset(),
    outline: rg.Box | None = None,
    graph: Graph | None = None,
) -> _Plan:
    """The groups of a spec (checked and, with ``fill``, filled as ``propose_assembly`` would, with the
    held rows it passes; a spec with errors is read leniently and its errors kept) or of a plan document.
    ``outline``: the outline's box in KiCad board nm, for the region forms."""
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
            sp, static, facts, intent, params, board_file="check", actor="check", fill=fill, held=held,
            outline=outline, graph=graph,
        )  # fmt: skip
    except au.SpecError as exc:
        # read as far as it goes (the lenient reader keeps the author's limits), so the numbers stay
        # meaningful when the check stopped at its error cap too
        plan = _lenient(sp, static, intent, outline)
        plan.errors = exc.errors
        plan.stopped = exc.stopped
        return plan
    plan = _from_doc(res.doc, static)
    plan.filled = dict(res.filled)
    return plan


def _num(v: Any) -> int | None:
    """Millimetres as nanometres, or ``None`` for a value that is not a finite number."""
    # the size first: an int too large for a float compares exactly, but math.isfinite would raise on it
    if isinstance(v, bool) or not isinstance(v, int | float) or abs(v) > 1e6 or not math.isfinite(v):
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


FRAME: Final = "KiCad board mm, as polygon_mm; y grows down: top (N) is y0, bottom (S) y1"


def board_info(
    box: Box | None,
    source: str = "board outline (Edge.Cuts), its bounding box",
    origin: tuple[int, int] = (0, 0),
) -> dict[str, Any]:
    """The board size the area numbers use, where it came from, which outputs depend on it, and the outline
    box ``[x0, y0, x1, y1]`` in the frame regions are written in (``box`` is board-local, ``origin`` the
    board's local origin)."""
    if box is None:
        return {"w_mm": None, "h_mm": None, "from": "no outline: pct, fill_pct and wide are not judged"}
    ab = rg.absolute(box, origin)
    assert ab is not None
    return {
        "w_mm": round((box[2] - box[0]) / 1e6, 1),
        "h_mm": round((box[3] - box[1]) / 1e6, 1),
        "box_mm": [round(v / 1e6, 3) for v in ab],
        "frame": FRAME,
        "from": source,
        "used_by": ["pct", "fill_pct", "wide", "clusters' width cap", "region forms"],
    }


def limits(params: Params, box: Box | None) -> dict[str, Any]:
    """The thresholds in force (heuristics): parts per leaf, own parts per block, the wide share and what it
    means on this board, the area factor, the deep depth, the misplaced minimum."""
    out: dict[str, Any] = {
        "leaf_parts": params.split_start_parts,
        "block_own_parts": block_own_parts(params),
        "wide_share": params.split_max_body_share_permille / 1000,
        "area_factor": params.area_factor_permille / 1000,
        "deep": DEEP,
        "misplaced_min": w_out(MISPLACED_MIN),
    }
    if box is not None:
        wide = min(box[2] - box[0], box[3] - box[1]) * params.split_max_body_share_permille // 1000
        out["wide_mm"] = round(wide / 1e6, 1)
        out["wide_mm2"] = mm2(wide * wide * 1000 // params.area_factor_permille)
        """Summed part area (``mm2`` of a row) at which a root's body reaches ``wide_mm``."""
    return out


_REF_LIKE: Final = re.compile(r"^[A-Za-z]+\d+[A-Za-z]?$")


def _named(note: str, ref: str) -> bool:
    """Whether an ``ack:`` item of the note names ``ref`` and gives a reason (words beyond references)."""
    for tag, text in note_items(note):
        words = re.findall(r"[A-Za-z0-9_.+-]+", text)
        if tag == "ack" and ref in words and any(not _REF_LIKE.match(w) for w in words):
            return True
    return False


def _note_lines(plan: _Plan) -> dict[str, list[str]]:
    """The notes' ``assume:``, ``ask:`` and ``change:`` items by marker, ``"<group>: <text>"``; the same text
    in several groups (a mirror copies its source's note) is listed once, with the other groups counted."""
    seen: dict[tuple[str, str], list[str]] = {}
    for gid in plan.order:
        for tag, text in note_items(plan.groups[gid].note):
            if tag in NOTE_TAGS:
                seen.setdefault((tag, text[:160]), []).append(gid)
    out: dict[str, list[str]] = {}
    for (tag, text), gids in seen.items():
        more = f" (+{len(gids) - 1} copies)" if len(gids) > 1 else ""
        out.setdefault(tag, []).append(f"{gids[0]}{more}: {text}")
    return out


def check_plan(
    g: Graph,
    static: BoardStatic,
    params: Params,
    plan: _Plan,
    box: Box | None = None,
    box_source: str = "board outline (Edge.Cuts), its bounding box",
) -> dict[str, Any]:
    """Numbers and warnings for ``plan`` (``read_plan``). Output: ``{schema, board, limits, totals,
    warnings: [{code, n, first}], deepest, unassigned, notes, groups: [row per group, plan order]}``."""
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
    adj: dict[int, list[tuple[int, int]]] = {}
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
        adj.setdefault(a, []).append((b, w))
        adj.setdefault(b, []).append((a, w))

    def related(x: str, y: str) -> bool:
        return x in chain[y] or y in chain[x]

    def twin(a: int, b: int) -> bool:
        return fps[a].lib_id == fps[b].lib_id and g.nodes[a].value == g.nodes[b].value

    def sole_master(r: int, h: str) -> bool:
        """``r`` is the only master of the leaf ``h`` (the part the leaf is built around)."""
        if G[h].children or g.tree.get(r) != r:
            return False
        return not any(o != r and g.tree.get(o) == o for o in G[h].own)

    def _cause(r: int, h: str, k: str, top: int, own: int, others: list[tuple[int, str]]) -> str | None:
        """Why a part tied more strongly elsewhere is not a warning, else ``None`` (see MISPLACED_KINDS)."""
        if r in G[h].reasons or _named(G[h].note, fps[r].ref):
            return "acknowledged"
        if top == own:
            return "tie"
        sibling = G[h].parent is not None and G[h].parent == G[k].parent
        if sibling and sole_master(r, h):
            return "sibling"  # a leaf's only IC: its own leaf has nothing else it could be tied to
        if own < MISPLACED_MIN and own * 1000 < OWN_MIN_SHARE * top:
            return None  # no real tie to its own group: whatever else pulls it, it is a warning
        pull = sum(w for o, w in adj.get(r, ()) if home.get(o) == k)
        mirrored = sum(w for o, w in adj.get(r, ()) if home.get(o) == k and twin(r, o))
        if pull and 2 * mirrored >= pull:
            return "mirror"
        if len(others) > 1 and -others[1][0] >= MISPLACED_MIN and -2 * others[1][0] >= top:
            return "shared"
        if sibling:
            return "sibling"
        return None

    flags: dict[str, list[str]] = {gid: [] for gid in plan.order}
    notes: dict[str, dict[str, list[str]]] = {gid: {} for gid in plan.order}
    warn: dict[str, list[str]] = {}

    def add(code: str, gid: str | None, text: str) -> None:
        warn.setdefault(code, []).append(text)
        if gid is not None:
            notes[gid].setdefault(code, []).append(text)

    # dependents away from their master (a low-confidence guess is only counted)
    above = apart_low = 0
    acked = {"apart": 0}
    mis_kind: dict[str, int] = dict.fromkeys(MISPLACED_KINDS, 0)
    soft: dict[str, list[str]] = {}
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
        if s in G[hs].reasons or _named(G[hs].note, fps[s].ref):
            acked["apart"] += 1
            continue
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
        if not others or -others[0][0] < own or -others[0][0] < MISPLACED_MIN:
            continue
        top, k = -others[0][0], others[0][1]
        text = f"{fps[r].ref}->{k} {w_out(top)}>{w_out(own)}"
        kind = _cause(r, h, k, top, own, others)
        if kind is None:
            add("misplaced", h, text)
        else:
            mis_kind[kind] += 1
            soft.setdefault(h, []).append(f"{text.replace('>', '=', 1) if kind == 'tie' else text} {kind}")

    box_area = (box[2] - box[0]) * (box[3] - box[1]) if box is not None else None
    short = min(box[2] - box[0], box[3] - box[1]) if box is not None else None
    regions = {str(r.get("id")): r for r in plan.regions if isinstance(r, Mapping)}
    held = {r: _region_in_effect(plan, x) for x in plan.order for r in G[x].own}  # part -> its region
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
        rid = _region_in_effect(plan, gid)
        reg = regions.get(rid) if rid is not None else None
        ref_area = _region_area(reg, box) if reg is not None else box_area
        if ref_area:
            row["pct"] = round(100 * body / ref_area, 1)
        if internal[gid] or cut[gid]:
            row["in"], row["cut"] = w_out(internal[gid]), w_out(cut[gid])
        f = flags[gid]
        leaf = not grp.children
        if leaf and len(rows_all) > params.split_start_parts:
            f.append(f"parts>{params.split_start_parts}")
        if not leaf and len(grp.own) > block_own_parts(params):
            f.append(f"own>{block_own_parts(params)}")
        if grp.parent is None and short is not None and len(rows_all) >= 2:
            width = isqrt(body)
            row["w_mm"] = round(width / 1e6, 1)
            if width * 1000 > params.split_max_body_share_permille * short:
                f.append("wide")
        # against its region, a group weighs only the parts that region holds (not a child's in another)
        in_reg = (
            sum(g.nodes[r].area_nm2 for r in rows_all if held.get(r) == rid) * params.area_factor_permille
        )
        if reg is not None and ref_area and in_reg // 1000 > ref_area:
            f.append("over_region")
        if leaf and len(grp.own) == 1 and not grp.single:
            f.append("lone")
        if depth[gid] >= DEEP:
            f.append("deep")
        masters = sum(1 for r in rows_all if g.tree.get(r) == r)
        if masters >= 2 and cut[gid] > internal[gid] and depth[gid] > 1:
            f.append("cut>in")
        for x in f:
            code = {"wide": "wide_root"}.get(x, "big_leaf" if x.startswith("parts>") else x)
            code = "big_block" if x.startswith("own>") else code
            add(code, None, gid)
        if f:
            row["flags"] = f
        for code, items in notes[gid].items():
            row[code] = items[:6] + ([f"+{len(items) - 6}"] if len(items) > 6 else [])
        if soft.get(gid):
            items = soft[gid]
            row["misplaced_ok"] = items[:6] + ([f"+{len(items) - 6}"] if len(items) > 6 else [])
        rows.append(row)

    region_rows = _region_totals(g, static, params, plan, regions, sub, box)
    for rr in region_rows:
        if "over_region" in rr.get("flags", ()):
            add("over_region", None, f"{rr['id']}: {rr['pct']}% of the region")
    for gid in plan.order:  # person_inside under a person group acts as person
        if plan.groups[gid].placement != "person_inside":
            continue
        up = plan.groups[gid].parent
        while up is not None and up in plan.groups and plan.groups[up].placement is None:
            up = plan.groups[up].parent
        if up is not None and up in plan.groups and plan.groups[up].placement == "person":
            add("hand_nested", gid, gid)
    named = set(home) | plan.ok
    unassigned = sorted((fps[r].ref for r in range(len(fps)) if r not in named), key=natural)
    if unassigned:
        warn["unassigned"] = unassigned
    for gid in plan.order:  # layout_from: own parts with no counterpart in the source stage freely
        lay = G[gid].layout
        if lay is None or lay["cluster"] not in sub:
            continue
        mapped = set(layout_pairs(static, sorted(sub[lay["cluster"]]), lay).values())
        left = [fps[r].ref for r in G[gid].own if r not in mapped]
        if left:
            add("layout_unmatched", gid, f"{gid}: {', '.join(left[:4])} not in {lay['cluster']}")
    chains = sorted((chain[gid] for gid in plan.order if not G[gid].children), key=lambda c: (-len(c), c))[:3]
    order = [
        "wide_root", "big_leaf", "big_block", "over_region", "apart", "misplaced", "lone", "deep", "cut>in",
        "unassigned", "hand_nested", "layout_unmatched",
    ]  # fmt: skip
    out: dict[str, Any] = {
        "schema": SCHEMA,
        "board": board_info(box, box_source, static.origin),
        "limits": limits(params, box),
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
            "apart_acknowledged": acked["apart"],
            "misplaced_not_warned": {k: v for k, v in mis_kind.items() if v},
        },
        "warnings": [{"code": c, "n": len(warn[c]), "first": warn[c][:SHOWN]} for c in order if c in warn],
        "deepest": [" > ".join(reversed(c)) for c in chains if len(c) > 1],
        "unassigned": unassigned[:UNASSIGNED_SHOWN],
        "groups": rows,
    }
    if box_area:
        named_area = sum(g.nodes[r].area_nm2 for r in home) * params.area_factor_permille // 1000
        out["totals"]["fill_pct"] = round(100 * named_area / box_area, 1)
    if region_rows:
        out["regions"] = region_rows
    if plan.filled is not None:
        out["filled"] = plan.filled
    noted = _note_lines(plan)
    if noted:
        out["notes"] = {t: {"n": len(noted[t]), "first": noted[t][:SHOWN]} for t in NOTE_TAGS if t in noted}
    if plan.errors:
        spec_errors(out, plan, 10)
    return out


def spec_errors(head: dict[str, Any], plan: _Plan, shown: int) -> None:
    """The first ``shown`` spec errors in ``head`` with their count, how many more there are, and whether
    the check stopped at its cap (then there are more still)."""
    head["spec_errors"] = plan.errors[:shown]
    head["spec_errors_n"] = len(plan.errors)
    head["spec_errors_more"] = max(0, len(plan.errors) - shown)
    if plan.stopped:
        head["spec_errors_stopped"] = f"the check stopped at {len(plan.errors)}; fix these and check again"


def cut_spec_errors(head: dict[str, Any], shown: int) -> None:
    """Keep only the first ``shown`` errors of a head ``spec_errors`` made, its counts kept right."""
    errs = head.get("spec_errors")
    if isinstance(errs, list) and len(errs) > shown:  # pyright: ignore[reportUnknownArgumentType]
        head["spec_errors"] = errs[:shown]
        head["spec_errors_more"] = int(head.get("spec_errors_n") or 0) - shown


REGION_GROUPS_CUT: Final = 3
"""Groups named per region row in a cut head."""


def cut_regions(head: dict[str, Any], shown: int) -> None:
    """Keep at most ``shown`` region rows in a head ``check_plan`` made, the ``over_region`` ones first, each
    naming at most ``REGION_GROUPS_CUT`` groups (``+N`` the rest); ``regions_more`` counts the rows left
    out (a plan may hold ``regions.MAX_REGIONS`` regions, more than a page holds)."""
    rows = head.get("regions")
    if not isinstance(rows, list):
        return
    regs = cast(list[dict[str, Any]], rows)
    order = [r for r in regs if r.get("flags")] + [r for r in regs if not r.get("flags")]
    kept: list[dict[str, Any]] = []
    for r in order[:shown]:
        gids = [str(x) for x in r.get("groups") or ()]
        more = int(gids.pop()[1:]) if gids and re.fullmatch(r"\+\d+", gids[-1]) else 0
        n = len(gids) + more
        if n > REGION_GROUPS_CUT:
            gids = [*gids[:REGION_GROUPS_CUT], f"+{n - REGION_GROUPS_CUT}"]
        elif more:
            gids.append(f"+{more}")
        kept.append({**r, "groups": gids})
    head["regions"] = kept
    left = int(head.get("regions_more") or 0) + len(regs) - len(kept)
    if left:
        head["regions_more"] = left


ROWS: Final = ("none", "flagged", "all")
"""Which group rows a check or block view returns: none (the head only), the flagged ones, all."""


def flagged(row: Mapping[str, Any]) -> bool:
    """A check row with something to act on: a flag or a warning (``misplaced_ok`` alone is not one)."""
    return bool(row.get("flags") or row.get("misplaced") or row.get("apart"))


def _region_in_effect(plan: _Plan, gid: str) -> str | None:
    """The region that holds a group: its own, else the nearest ancestor's (the runner reads it so)."""
    cur: str | None = gid
    seen: set[str] = set()
    while cur is not None and cur in plan.groups and cur not in seen:
        rid = plan.groups[cur].region
        if isinstance(rid, str):
            return rid
        seen.add(cur)
        cur = plan.groups[cur].parent
    return None


def _region_totals(
    g: Graph,
    static: BoardStatic,
    params: Params,
    plan: _Plan,
    regions: Mapping[str, Any],
    sub: Mapping[str, set[int]],
    box: Box | None,
) -> list[dict[str, Any]]:
    """Per region (plan order of first use, then the rest by id): its box in board mm, its area, the groups
    in it (a group whose ancestor is in the same region counts once, with the ancestor), the summed body
    area of the parts it holds (a part counts once, in the region in effect for its group) and its share
    of the region; ``over_region`` when the sum is larger than the region. Body area, not a packing test."""
    ab = rg.absolute(box, static.origin) if box is not None else None
    used: dict[str, list[str]] = {}
    for gid in plan.order:
        rid = plan.groups[gid].region
        if not isinstance(rid, str) or rid not in regions:
            continue
        up = plan.groups[gid].parent
        nested = False
        while up is not None and up in plan.groups:
            if plan.groups[up].region == rid:
                nested = True
                break
            up = plan.groups[up].parent
        if not nested:
            used.setdefault(rid, []).append(gid)
    out: list[dict[str, Any]] = []
    for rid in [*used, *sorted(r for r in regions if r not in used)]:
        reg = regions[rid]
        area = _region_area(reg, box)
        row: dict[str, Any] = {"id": rid}
        rb = rg.bbox(reg, ab)
        if rb is not None:
            row["box_mm"] = [round(v / 1e6, 3) for v in rb]
        if area:
            row["mm2"] = mm2(area)
        gids = used.get(rid, [])
        # the parts this region holds: a group's own parts go to the region in effect for that group, so a
        # child with a region of its own counts there and not again under its parent's region
        rows_in = {r for x in plan.order if _region_in_effect(plan, x) == rid for r in plan.groups[x].own}
        body = sum(g.nodes[r].area_nm2 for r in rows_in) * params.area_factor_permille // 1000
        row["groups"] = gids[:SHOWN] + ([f"+{len(gids) - SHOWN}"] if len(gids) > SHOWN else [])
        row["body_mm2"] = mm2(body)
        if area:
            row["pct"] = round(100 * body / area, 1)
            if body > area:
                row["flags"] = ["over_region"]
        out.append(row)
    return out


BLOCK_ROWS: Final = 500
"""Leaf-pair rows the block view returns (the MCP page limit of the view)."""


def block_view(g: Graph, static: BoardStatic, plan: _Plan, limit: int = BLOCK_ROWS) -> dict[str, Any]:
    """The graph at the plan's block level: leaf-to-leaf weights (each part counts in the group that names
    it) as rows, and root-to-root weights in the head, heaviest first, with the heaviest nets (``*``: a
    control net). The head counts unassigned parts as the check does (``unassigned_ok`` excluded) and
    carries the spec's errors when it was read leniently."""
    home: dict[int, str] = {}
    for gid in plan.order:
        for r in plan.groups[gid].own:
            home.setdefault(r, gid)
    root: dict[str, str] = {}
    for gid in plan.order:
        p = plan.groups[gid].parent
        root[gid] = root[p] if p is not None and p in root else gid
    roots = block_rows(g, static, {r: root[h] for r, h in home.items()}, 30)
    head: dict[str, Any] = {
        "level": "group that names the part",
        "roots": roots,
        "unassigned": sum(1 for r in range(len(static.footprints)) if r not in home and r not in plan.ok),
    }
    if plan.errors:  # a spec read leniently: say so, as the check does
        spec_errors(head, plan, 3)
    return {"head": head, "rows": block_rows(g, static, home, limit)}
