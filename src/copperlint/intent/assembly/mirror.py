# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
"""Mirror groups of a planner spec: a group, with everything below it, declared as the copy of another. Pure.

A board with two identical channels has every part twice. The planner writes one channel and declares the
other a mirror; ``author`` expands the mirror into normal groups before it checks anything, so the plan file
holds plain groups::

    - id: ch2_core
      mirror: {of: ch1_core}                 # by sheet instance (the default when parts have sheet paths)
      label: CH2 core                        # optional: label, note, order, region, kind, domain, slack_mm
    - id: ain2
      mirror: {of: ain1, offset: 3, map: {R1408: R1406}, skip: [U1407]}

``mirror`` fields: ``of`` (required: a group written out in the spec, not a mirror), ``by`` (``sheet``,
``offset`` or ``map``; default ``offset`` when ``offset`` is given, else ``sheet``), ``sheet`` (the target
instance when the source sheet has several others: its sheet name such as ``CH2`` or a path of sheet UUIDs),
``offset`` (an integer added to the number of each reference), ``map`` (``{source ref: target ref}``, applied
before the method: the exceptions), ``skip`` (source parts not copied, e.g. a part both channels share),
``rename`` (``{text: replacement}`` applied to the copied labels; to the copied notes too only with
``rename_notes: true``, since a note's ``assume:``/``ask:`` text usually names the source on purpose),
``geometry`` (free text, such as the mirror axis or side: written into the note only; no placement
behaviour), ``pattern`` and ``channel`` (together: the copy is that channel of an approved ``layout_patterns``
array entry, so the assembler puts it on its lattice site with the reference channel's arrangement; the
lattice itself lives only in the intent entry).

*By sheet*: in KiCad every instance of a hierarchical sheet holds the same symbols under its own sheet path,
so the counterpart of a part is the part with the same symbol at the same place in the other instance. The
target instance is the one the source parts share most (or the one ``sheet`` names); several equally good
instances are an error that asks for ``sheet``.

Child ids are renamed by replacing the source id at their start with the mirror's id (``ch1_core_eai`` ->
``ch2_core_eai``), else by prefixing ``<mirror id>.``. Regions below the mirror's root are not copied (a
mirror sits elsewhere on the board). Every part that cannot be mapped, or maps ambiguously, is a spec error;
a counterpart with another value or another sheet file is a warning.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol

from copperlint.core.model import BoardStatic
from copperlint.intent.assembly import model
from copperlint.rules.tokens import resolve

PATTERN_KEYS: Final = ("pattern", "channel")
MIRROR_KEYS: Final = (
    "of",
    "by",
    "sheet",
    "offset",
    "map",
    "skip",
    "rename",
    "rename_notes",
    "geometry",
    *PATTERN_KEYS,
)
OWN_KEYS: Final = ("id", "mirror", "label", "note", "order", "region", "kind", "domain", "slack_mm")
"""Group fields allowed beside ``mirror``: they override the copied root's."""
METHODS: Final = ("sheet", "offset", "map")
OFFSET_MAX: Final = 1_000_000
RENAME_MAX: Final = 20
RENAME_TEXT_MAX: Final = 40
"""Longest text on either side of a ``rename`` pair."""
GEOMETRY_MAX: Final = 200
_COPIED: Final = ("label", "note", "kind", "domain", "slack_mm", "leaf", "single", "single_reason")
_REF_NUM: Final = re.compile(r"^(.*?)(\d+)$")


class Sink(Protocol):
    """What the expansion reports to: the spec check's error list, warnings and token budget."""

    def err(self, path: str, message: str, code: str = "invalid_plan") -> None: ...
    def warn(self, code: str, detail: str) -> None: ...
    def tick(self, path: str) -> None: ...


@dataclass
class Expanded:
    groups: list[Any]
    """The spec's groups with each mirror replaced by its copy (the input objects are not changed)."""
    paths: dict[int, str] = field(default_factory=lambda: {})
    """``id()`` of each copied group -> the path errors name (``groups[7].mirror(ch1_core_eai)``)."""
    failed: set[int] = field(default_factory=lambda: set())
    """``id()`` of the stand-ins of mirrors that could not be expanded (their errors are reported)."""
    rows: list[dict[str, Any]] = field(default_factory=lambda: [])
    """One row per mirror: ``{mirror, of, by, pairs [[source ref, target ref]], skipped}``."""


class _Board:
    """Lookups over the board's references and sheet paths, built once per spec."""

    def __init__(self, static: BoardStatic) -> None:
        fps = static.footprints
        self.fps = fps
        self.by_ref: dict[str, list[int]] = {}
        for r, fp in enumerate(fps):
            self.by_ref.setdefault(fp.ref, []).append(r)
        self.segs: dict[int, tuple[str, ...]] = {}
        self.sym: dict[int, str] = {}
        self.at: dict[tuple[tuple[str, ...], str], list[int]] = {}
        self.by_sym: dict[str, list[int]] = {}
        self.names: dict[str, set[tuple[str, ...]]] = {}
        for r, fp in enumerate(fps):
            if fp.symbol_path is None:
                continue
            parts = fp.symbol_path.split("/")[1:]
            segs, sym = tuple(parts[:-1]), parts[-1]
            self.segs[r], self.sym[r] = segs, sym
            self.at.setdefault((segs, sym), []).append(r)
            self.by_sym.setdefault(sym, []).append(r)
            name = fp.field("Sheetname")
            if segs and name:
                comps = [c for c in name.split("/") if c]
                for k in range(1, min(len(comps), len(segs)) + 1):
                    self.names.setdefault("/".join(comps[:k]), set()).add(segs[:k])

    def token(self, row: int) -> str:
        """The name a copied member gets: its reference when that is unique, else its symbol path."""
        fp = self.fps[row]
        return fp.ref if len(self.by_ref.get(fp.ref, ())) == 1 else fp.key

    def label(self, segs: tuple[str, ...]) -> str:
        """A sheet instance as the person knows it (``/CH2/``), else its first UUID characters."""
        for name, found in sorted(self.names.items()):
            if segs in found and len(name.split("/")) == len(segs):
                return f"/{name}/"
        return "/" + "/".join(s[:8] for s in segs) + "/"

    def instance(self, value: str) -> list[tuple[str, ...]]:
        """Sheet instances a ``sheet`` value names: a sheet name (``CH2``, ``/CH2/Logic/``) or a path."""
        name = value.strip().strip("/")
        found = set(self.names.get(name, ()))
        segs = tuple(s for s in value.split("/") if s)
        if segs and any(v[: len(segs)] == segs for v in self.segs.values()):
            found.add(segs)
        return sorted(found)


def expand(groups: list[Any], static: BoardStatic, intent: Mapping[str, Any], sink: Sink) -> Expanded:
    """The spec's groups with every mirror expanded; problems go to ``sink``."""
    found: list[tuple[Mapping[str, Any], str]] = []
    by_id: dict[str, tuple[Mapping[str, Any], str]] = {}

    def index(raw: Any, path: str, depth: int) -> None:
        if not isinstance(raw, Mapping) or depth > model.MAX_DEPTH + 1:
            return  # (the spec check reports both)
        if "mirror" in raw:
            found.append((raw, path))
            return
        gid = raw.get("id")
        if isinstance(gid, str):
            by_id.setdefault(gid, (raw, path))
        kids = raw.get("children")
        if isinstance(kids, list):
            for j, k in enumerate(kids):
                index(k, f"{path}.children[{j}]", depth + 1)

    for i, g in enumerate(groups):
        index(g, f"groups[{i}]", 0)
    out = Expanded(groups)
    if not found:
        return out
    board = _Board(static)
    copies: dict[int, Mapping[str, Any]] = {}
    budget = [_GROUP_BUDGET]
    cache: dict[str, int | None] = {}
    for raw, path in found:
        copy = _Mirror(raw, path, board, static, intent, sink, by_id, out, budget, cache).run()
        if copy is None:
            copy = {"id": raw.get("id")}
            out.failed.add(id(copy))
            out.paths[id(copy)] = path
        copies[id(raw)] = copy

    def rebuild(raw: Any, depth: int) -> Any:
        if id(raw) in copies:
            return copies[id(raw)]
        if not isinstance(raw, Mapping) or depth > model.MAX_DEPTH + 1:
            return raw
        kids = raw.get("children")
        if not isinstance(kids, list):
            return raw
        return {**raw, "children": [rebuild(k, depth + 1) for k in kids]}

    out.groups = [rebuild(g, 0) for g in groups]
    return out


@dataclass(frozen=True)
class Counterparts:
    pairs: dict[int, int]
    """Source row -> counterpart row; a part without exactly one counterpart is left out."""
    problems: tuple[str, ...]
    """Why parts are left out or look odd, in the order found."""


class _Collect:
    def __init__(self) -> None:
        self.problems: list[str] = []

    def err(self, path: str, message: str, code: str = "invalid_plan") -> None:
        self.problems.append(message)

    def warn(self, code: str, detail: str) -> None:
        self.problems.append(detail)

    def tick(self, path: str) -> None:
        pass


def counterparts(
    static: BoardStatic,
    rows: Sequence[int],
    *,
    by: Literal["sheet", "offset"] = "sheet",
    sheet: str | None = None,
    offset: int = 0,
) -> Counterparts:
    """The counterpart of each of ``rows`` in another channel, mapped as a mirror group is: the same symbol
    in another sheet instance (``by="sheet"``; ``sheet`` names the instance when there are several) or the
    reference number plus ``offset``."""
    sink = _Collect()
    mirror = _Mirror({}, "", _Board(static), static, {}, sink, {}, Expanded([]), [0], {})
    pairs: dict[int, int] = {}
    if by == "offset":
        mirror.by_offset(list(rows), offset, pairs)
    else:
        mirror.by_sheet(list(rows), sheet, pairs)
    mirror.check(list(rows), pairs, by)
    return Counterparts(pairs, tuple(sink.problems))


_GROUP_BUDGET: Final = 2000
"""Most groups all mirrors may copy together (the spec's own group cap)."""


class _Mirror:
    def __init__(
        self,
        raw: Mapping[str, Any],
        path: str,
        board: _Board,
        static: BoardStatic,
        intent: Mapping[str, Any],
        sink: Sink,
        by_id: Mapping[str, tuple[Mapping[str, Any], str]],
        out: Expanded,
        budget: list[int],
        cache: dict[str, int | None],
    ) -> None:
        self.raw, self.path, self.board, self.static, self.intent = raw, path, board, static, intent
        self.sink, self.by_id, self.out, self.budget, self.cache = sink, by_id, out, budget, cache
        self.mp = f"{path}.mirror"
        self.ok = True
        self.desc = "map"

    def err(self, path: str, message: str, code: str = "invalid_plan") -> None:
        self.ok = False
        self.sink.err(path, message, code)

    def run(self) -> dict[str, Any] | None:
        raw, mp = self.raw, self.mp
        spec = raw.get("mirror")
        if not isinstance(spec, Mapping):
            self.err(mp, "must be a mapping with of (the group to copy)")
            return None
        for k in spec:
            if k not in MIRROR_KEYS:
                self.err(f"{mp}.{_cut(k)}", f"unknown field; fields: {', '.join(MIRROR_KEYS)}")
        for k in raw:
            if k not in OWN_KEYS:
                self.err(
                    f"{self.path}.{_cut(k)}",
                    f"a mirror takes its parts from its source; beside mirror only {', '.join(OWN_KEYS[2:])}",
                )
        mid = raw.get("id")
        of = spec.get("of")
        if not isinstance(of, str) or of not in self.by_id:
            self.err(f"{mp}.of", f"names no group written out in the spec: {_cut(of)}")
            return None
        if not isinstance(mid, str) or not model.ID_RE.match(mid):
            return None  # the spec check reports the id
        method = self.method(spec)
        src = self.by_id[of][0]
        groups = self.source(src)
        if groups is None or method is None:
            return None
        rows = self.rows(groups)
        pairs, skipped = self.mapping(spec, method, rows)
        if not self.ok:
            return None
        copy = self.copy(src, of, mid, pairs, spec)
        self.out.rows.append(
            {
                "mirror": mid,
                "of": of,
                "by": self.desc,
                "pairs": [[self.board.fps[s].ref, self.board.fps[pairs[s]].ref] for s in rows if s in pairs],
                "skipped": [self.board.fps[s].ref for s in rows if s in skipped],
            }
        )
        return copy

    # ---- the spec -----------------------------------------------------------------------------------

    def method(self, spec: Mapping[str, Any]) -> str | None:
        mp = self.mp
        offset = spec.get("offset")
        by = spec.get("by", "offset" if offset is not None else "sheet")
        if by not in METHODS:
            self.err(f"{mp}.by", f"must be one of {', '.join(METHODS)}")
            return None
        if by == "offset":
            if not isinstance(offset, int) or isinstance(offset, bool) or not 0 < abs(offset) <= OFFSET_MAX:
                self.err(f"{mp}.offset", f"by offset needs an integer offset, 1..{OFFSET_MAX} either way")
                return None
        elif offset is not None:
            self.err(f"{mp}.offset", "offset is for by offset")
        if spec.get("sheet") is not None and (by != "sheet" or not isinstance(spec.get("sheet"), str)):
            self.err(f"{mp}.sheet", "sheet names the target instance (text) for by sheet")
        geometry = spec.get("geometry")
        if geometry is not None and (not isinstance(geometry, str) or len(geometry) > GEOMETRY_MAX):
            self.err(f"{mp}.geometry", f"must be text of at most {GEOMETRY_MAX} characters")
        named = [spec.get(k) for k in PATTERN_KEYS]
        if any(v is not None for v in named) and not all(
            isinstance(v, str) and 0 < len(v) <= model.PATTERN_TEXT_MAX for v in named
        ):
            self.err(f"{mp}.pattern", "pattern (an entry id) and channel (a channel id) go together, as text")
        rename = spec.get("rename")
        if rename is not None and not _rename_ok(rename):
            self.err(
                f"{mp}.rename",
                f"must map text to text, at most {RENAME_MAX} pairs of {RENAME_TEXT_MAX} characters each",
            )
        if "rename_notes" in spec and not isinstance(spec.get("rename_notes"), bool):
            self.err(f"{mp}.rename_notes", "must be true or false")
        return by

    def source(self, src: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
        """The groups of the source subtree, root first (a budget stops runaway copies)."""
        out: list[Mapping[str, Any]] = []
        stack: list[tuple[Mapping[str, Any], int]] = [(src, 0)]
        while stack:
            g, depth = stack.pop()
            if "mirror" in g:
                self.err(
                    f"{self.mp}.of", f"{_cut(g.get('id'))} below the source is a mirror: copy written groups"
                )
                return None
            out.append(g)
            self.budget[0] -= 1
            if self.budget[0] < 0:
                self.err(self.mp, f"mirrors copy more than {_GROUP_BUDGET} groups")
                return None
            kids = g.get("children")
            if isinstance(kids, list) and depth <= model.MAX_DEPTH:
                stack.extend((k, depth + 1) for k in reversed(kids) if isinstance(k, Mapping))
        return out

    def row(self, token: Any, path: str) -> int | None:
        """The row a part name resolves to; every name read counts against the spec's token budget, so
        mirrors of a large source cannot multiply the work."""
        self.sink.tick(path)
        if isinstance(token, Mapping):
            token = token.get("ref") or token.get("id")
        if not isinstance(token, str) or not token or len(token) > model.TOKEN_MAX:
            return None
        if token not in self.cache:
            self.cache[token] = resolve(self.static, self.intent, token).row
        return self.cache[token]

    def rows(self, groups: Sequence[Mapping[str, Any]]) -> list[int]:
        """Every part the source names, in spec order (names that do not resolve are the source's errors)."""
        seen: dict[int, None] = {}
        for g in groups:
            ms = g.get("members")
            for m in ms if isinstance(ms, list) else ():
                r = self.row(m, self.mp)
                if r is not None:
                    seen.setdefault(r)
        return list(seen)

    def mapping(
        self, spec: Mapping[str, Any], method: str, rows: list[int]
    ) -> tuple[dict[int, int], set[int]]:
        """Source row -> target row: the explicit ``map`` first, then the method; and the skipped rows."""
        fps, mp = self.board.fps, self.mp
        inside = set(rows)
        pairs: dict[int, int] = {}
        skipped: set[int] = set()
        raw_map = spec.get("map") or {}
        if not isinstance(raw_map, Mapping):
            self.err(f"{mp}.map", "must map source refs to target refs")
            raw_map = {}
        for k, v in raw_map.items():
            p = f"{mp}.map.{_cut(k)}"
            s, t = self.row(k, p), self.row(v, p)
            if s is None or t is None:
                self.err(p, f"not a part on the board: {_cut(k if s is None else v)}", "unknown_component")
            elif s not in inside:
                self.err(p, f"{fps[s].ref} is not a part of the source")
            else:
                pairs[s] = t
        raw_skip = spec.get("skip") or []
        if not isinstance(raw_skip, list):
            self.err(f"{mp}.skip", "must be a list of source refs")
            raw_skip = []
        for j, k in enumerate(raw_skip):
            p = f"{mp}.skip[{j}]"
            s = self.row(k, p)
            if s is None:
                self.err(p, f"not a part on the board: {_cut(k)}", "unknown_component")
            elif s not in inside:
                self.err(p, f"{fps[s].ref} is not a part of the source")
            else:
                skipped.add(s)
        todo = [r for r in rows if r not in pairs and r not in skipped]
        self.desc = "map"
        if method == "offset":
            self.by_offset(todo, int(spec["offset"]), pairs)
        elif method == "sheet":
            self.by_sheet(todo, spec.get("sheet"), pairs)
        else:
            for r in todo:
                self.err(mp, f"{fps[r].ref} is not in map: add it, or skip it", "mirror_unmapped")
        self.check(rows, pairs, method)
        return pairs, skipped

    def by_offset(self, todo: list[int], offset: int, pairs: dict[int, int]) -> None:
        fps = self.board.fps
        self.desc = f"refs {offset:+d}"
        for r in todo:
            m = _REF_NUM.match(fps[r].ref)
            n = int(m.group(2)) + offset if m else -1
            hits = self.board.by_ref.get(f"{m.group(1)}{n}", []) if m and n >= 0 else []
            if len(hits) == 1:
                pairs[r] = hits[0]
            elif hits:
                self.err(self.mp, f"{fps[r].ref}{offset:+d} names {len(hits)} parts", "mirror_ambiguous")
            else:
                self.err(
                    self.mp, f"{fps[r].ref}{offset:+d}: no such part; map it or skip it", "mirror_unmapped"
                )

    def by_sheet(self, todo: list[int], sheet: Any, pairs: dict[int, int]) -> None:
        b, fps, mp = self.board, self.board.fps, self.mp
        if not todo:
            return
        if not any(r in b.segs for r in todo):
            self.err(mp, "the source's parts have no sheet paths: use offset or map", "mirror_unmapped")
            return
        if isinstance(sheet, str):
            named = b.instance(sheet)
            if len(named) != 1:
                what = "names no sheet instance" if not named else f"names {len(named)} sheet instances"
                self.err(f"{mp}.sheet", f"{_cut(sheet)} {what}")
                return
            target = named[0]
        else:
            votes: Counter[tuple[str, ...]] = Counter()
            for r in todo:
                segs = b.segs.get(r)
                if segs is None:
                    continue
                tops: set[tuple[str, ...]] = set()
                for q in b.by_sym.get(b.sym[r], ()):
                    other = b.segs[q]
                    if q == r or len(other) != len(segs) or other == segs:
                        continue
                    last = max(i for i in range(len(segs)) if segs[i] != other[i])
                    tops.add(other[: last + 1])
                votes.update(tops)
            if not votes:
                self.err(
                    mp,
                    "no other instance of the source's sheets holds the same symbols: use offset or map",
                    "mirror_unmapped",
                )
                return
            best = max(votes.values())
            top = sorted(k for k, v in votes.items() if v == best)
            if len(top) > 1:
                names = ", ".join(b.label(t) for t in top[:4])
                self.err(
                    f"{mp}.sheet", f"the source's sheets have several other instances ({names}): name one"
                )
                return
            target = top[0]
        n = len(target)
        sources: Counter[tuple[str, ...]] = Counter()
        for r in todo:
            segs = b.segs.get(r)
            if segs is None:
                self.err(mp, f"{fps[r].ref} has no sheet path: map it or skip it", "mirror_unmapped")
                continue
            if segs[:n] == target:
                self.err(
                    mp, f"{fps[r].ref} is inside the target instance {b.label(target)}", "mirror_unmapped"
                )
                continue
            hits = b.at.get((target + segs[n:], b.sym[r]), []) if len(segs) >= n else []
            if len(hits) == 1:
                pairs[r] = hits[0]
                sources[segs[:n]] += 1
            elif hits:
                self.err(mp, f"{fps[r].ref}: {len(hits)} parts in {b.label(target)}", "mirror_ambiguous")
            else:
                where = b.label(segs) if segs else "the root sheet"
                self.err(
                    mp,
                    f"{fps[r].ref} ({where}) has no counterpart in {b.label(target)}: map it or skip it",
                    "mirror_unmapped",
                )
        src = sorted(sources, key=lambda s: (-sources[s], s))
        self.desc = f"sheet {b.label(src[0]) if src else '?'} -> {b.label(target)}"

    def check(self, rows: list[int], pairs: dict[int, int], method: str) -> None:
        fps, mp = self.board.fps, self.mp
        seen: dict[int, int] = {}
        for s in rows:
            t = pairs.get(s)
            if t is None:
                continue
            if t == s:
                self.err(mp, f"{fps[s].ref} maps to itself")
            elif t in seen:
                self.err(mp, f"{fps[t].ref} is the counterpart of {fps[seen[t]].ref} and {fps[s].ref}")
            seen.setdefault(t, s)
            va, vb = fps[s].field("Value"), fps[t].field("Value")
            if va and vb and va != vb:
                self.sink.warn(
                    "mirror_value", f"{self.raw.get('id')}: {fps[t].ref} ({vb}) for {fps[s].ref} ({va})"
                )
            fa, fb = fps[s].field("Sheetfile"), fps[t].field("Sheetfile")
            if method != "sheet" and fa and fb and fa != fb:
                self.sink.warn(
                    "mirror_sheet", f"{self.raw.get('id')}: {fps[t].ref} ({fb}) for {fps[s].ref} ({fa})"
                )

    # ---- the copy -----------------------------------------------------------------------------------

    def copy(
        self,
        src: Mapping[str, Any],
        of: str,
        mid: str,
        pairs: Mapping[int, int],
        spec: Mapping[str, Any],
    ) -> dict[str, Any]:
        raw = spec.get("rename")
        rename: dict[str, str] = {}
        if _rename_ok(raw):
            assert isinstance(raw, Mapping)
            rename = {str(a): str(b) for a, b in raw.items()}
        # one pass, longest text first: a replacement is never replaced again ({CH1: CH2, CH2: CH3} keeps CH2)
        swap = re.compile("|".join(re.escape(a) for a in sorted(rename, key=lambda a: (-len(a), a))))
        most = {"label": model.LABEL_MAX, "note": model.NOTE_MAX}
        notes_too = spec.get("rename_notes") is True

        def text(v: Any, key: str, gid_: Any) -> Any:
            if key == "note" and not notes_too:
                return v
            if not isinstance(v, str) or not rename or len(v) > most[key]:
                return v  # (a source text over its cap is the source's own error)
            out = swap.sub(lambda m: rename[m.group(0)], v)
            if len(out) > most[key]:
                self.err(
                    f"{self.mp}.rename",
                    f"{key} of {_cut(gid_)} grows to {len(out)} characters, over {most[key]}",
                )
                return out[: most[key]]
            return out

        def gid(v: Any) -> Any:
            if not isinstance(v, str):
                return v
            own = v.startswith(of) and (len(v) == len(of) or v[len(of)] in "_.:-")
            return mid + v[len(of) :] if own else f"{mid}.{v}"

        def tok(token: Any, path: str) -> str | None:
            r = self.row(token, path)
            t = None if r is None else pairs.get(r)
            return None if t is None else self.board.token(t)

        dropped: list[str] = []
        made: dict[str, str] = {}

        def one(g: Mapping[str, Any], depth: int) -> dict[str, Any]:
            c: dict[str, Any] = {"id": gid(g.get("id"))}
            new, old = c["id"], g.get("id")
            if isinstance(new, str) and isinstance(old, str):
                if new in made and made[new] != old:
                    self.err(
                        self.mp,
                        f"{_cut(made[new], 40)} and {_cut(old, 40)} both become {_cut(new, 40)} in the copy: "
                        f"rename one of them in {_cut(of, 40)}",
                    )
                made.setdefault(new, old)
            for k in _COPIED:
                if k in g:
                    c[k] = text(g[k], k, c["id"]) if k in ("label", "note") else g[k]
            if g.get("region") is not None and (depth > 0 or "region" not in self.raw):
                dropped.append(str(c["id"]))
            order = g.get("order")
            if order is not None:
                c["order"] = [gid(x) for x in order] if isinstance(order, list) else order
            ms: list[Any] = []
            raw_ms = g.get("members")
            for m in raw_ms if isinstance(raw_ms, list) else []:
                t = tok(m, self.mp)
                if t is not None:
                    reason = m.get("reason") if isinstance(m, Mapping) else None
                    ms.append({"ref": t, "reason": reason} if reason else t)
            if "members" in g:
                c["members"] = ms
            if g.get("seed") is not None:
                t = tok(g["seed"], self.mp)
                if t is not None:
                    c["seed"] = t
            slack = g.get("member_slack", g.get("member_slack_mm"))
            if isinstance(slack, Mapping):
                c["member_slack"] = {t: mm for k, mm in slack.items() if (t := tok(k, self.mp)) is not None}
            kids = g.get("children")
            if isinstance(kids, list) and depth <= model.MAX_DEPTH:  # (deeper: the source's own error)
                c["children"] = [one(k, depth + 1) for k in kids if isinstance(k, Mapping)]
            self.out.paths[id(c)] = f"{self.path}.mirror({_cut(g.get('id'))})"
            return c

        root = one(src, 0)
        for k in OWN_KEYS[2:]:
            if k in self.raw:
                root[k] = self.raw[k]
        for k in PATTERN_KEYS:
            if k in spec:
                root[k] = spec[k]
        note = self.raw.get("note", root.get("note"))
        if note is None or isinstance(note, str):
            geometry = spec.get("geometry")
            how = f"{self.desc}; geometry: {geometry}" if isinstance(geometry, str) else self.desc
            tag = f"Mirror of {of} ({how})."
            full = f"{tag} {note}" if note else tag
            if len(full) > model.NOTE_MAX:
                self.sink.warn("mirror_note_cut", f"{mid}: note cut to {model.NOTE_MAX} characters")
                full = full[: model.NOTE_MAX]
            root["note"] = full
        if dropped:
            self.sink.warn("mirror_region", f"{mid}: regions not copied to {', '.join(dropped[:5])}")
        return root


def _rename_ok(rename: Any) -> bool:
    return (
        isinstance(rename, Mapping)
        and len(rename) <= RENAME_MAX
        and all(
            isinstance(k, str)
            and 0 < len(k) <= RENAME_TEXT_MAX
            and isinstance(v, str)
            and len(v) <= RENAME_TEXT_MAX
            for k, v in rename.items()
        )
    )


def _cut(v: Any, n: int = 60) -> str:
    text = v if isinstance(v, str) else repr(v)
    return text if len(text) <= n else text[: n - 3] + "..."
