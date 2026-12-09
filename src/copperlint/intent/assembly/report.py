"""The fill report of a planner spec (``author.Authored.report``) as rows a tool result can page. Pure.

Sections, in this order (the most telling first): ``warnings``, ``lost``, ``loose``, ``leaves``, ``graph``
(``fill: graph`` only), ``mirrors``.
Views: ``full`` keeps every field; ``compact`` (the default) folds each row into short text::

    lost    {ref, master, why, tie: "RULE via", in, master_in}
    loose   {block, <why>: [refs]}             a boundary or room part reads "R514 (U310 in ch1_ina)"
    leaves  {leaf, seed, add: ["C12 via net"], new?}
    graph   {leaf, master, add: ["R12 series at driver ~medium"]}
    mirrors {mirror, of, by, pairs: "U301=U901 R305=R905", skipped?}

``summary`` gives the counts only. A long row is split into rows of at most ``CHUNK`` items and about
``ROW_CHARS`` characters (``cont: true`` on the rest), and a long warning into pieces of its detail, so every
row fits a page.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

SECTIONS: Final = ("warnings", "lost", "loose", "leaves", "graph", "mirrors")
VIEWS: Final = ("summary", "compact", "full")
CHUNK: Final = 80
"""Most items (parts added, loose parts, mirror pairs) in one row."""
ROW_CHARS: Final = 2400
"""About the most characters of items (or of a warning's detail) in one row."""

Row = tuple[str, dict[str, Any]]


def rows(report: Mapping[str, Any], view: str, groups: Iterable[str] | None = None) -> list[Row]:
    """``(section, row)`` pairs of the report for ``view``, narrowed to the blocks in ``groups`` (warnings
    are always kept)."""
    if view == "summary":
        return []
    want = None if groups is None else set(groups)
    full = view == "full"
    out: list[Row] = []
    for w in report.get("warnings") or ():
        detail = w.get("detail")
        if not isinstance(detail, str) or len(detail) <= ROW_CHARS:
            out.append(("warnings", dict(w)))
            continue
        for i in range(0, len(detail), ROW_CHARS):
            out.append(("warnings", _cont({**w, "detail": detail[i : i + ROW_CHARS]}, i)))
    for d in report.get("lost") or ():
        if want is None or d.get("block") in want:
            out.append(("lost", dict(d) if full else _lost(d)))
    for blk in report.get("loose") or ():
        if want is None or blk["block"] in want:
            for i, part in enumerate(_chunks(blk["parts"])):
                row = {"block": blk["block"], "parts": part} if full else _loose(blk["block"], part)
                out.append(("loose", _cont(row, i)))
    for lf in report.get("leaves") or ():
        if want is None or lf["block"] in want:
            for i, part in enumerate(_chunks(lf["add"])):
                out.append(("leaves", _cont({**lf, "add": part} if full else _leaf(lf, part), i)))
    for gr in report.get("graph") or ():
        if want is None or gr["block"] in want:
            for i, part in enumerate(_chunks(gr["add"])):
                out.append(("graph", _cont({**gr, "add": part} if full else _graph(gr, part), i)))
    for m in report.get("mirrors") or ():
        if want is None or m["mirror"] in want or m["of"] in want:
            for i, part in enumerate(_chunks(m["pairs"])):
                row = {**m, "pairs": part} if full else _mirror(m, part)
                if i:
                    row.pop("skipped", None)
                out.append(("mirrors", _cont(row, i)))
    return out


def page(view: str, summary: Mapping[str, Any] | None, chunk: Sequence[Row]) -> dict[str, Any]:
    """One page: the rows grouped back into their sections (``summary`` on the first page only)."""
    out: dict[str, Any] = {"view": view}
    if summary is not None:
        out["summary"] = dict(summary)
    for section, row in chunk:
        out.setdefault(section, []).append(row)
    return out


def _chunks(items: Sequence[Any]) -> list[Sequence[Any]]:
    """``items`` in runs of at most ``CHUNK`` items and about ``ROW_CHARS`` characters (at least one)."""
    out: list[Sequence[Any]] = []
    start, chars = 0, 0
    for i, item in enumerate(items):
        n = len(json.dumps(item, ensure_ascii=False, default=str)) + 1
        if i > start and (i - start >= CHUNK or chars + n > ROW_CHARS):
            out.append(items[start:i])
            start, chars = i, 0
        chars += n
    out.append(items[start:])
    return out


def _cont(row: dict[str, Any], i: int) -> dict[str, Any]:
    return {**row, "cont": True} if i else row


def _lost(d: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "ref": d["ref"],
        "master": d["master"],
        "why": d["why"],
        "tie": f"{d['rule']} {d['via']}",
        "in": d["in"],
        "master_in": d["master_in"],
    }


def _loose(block: str, parts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"block": block}
    for p in parts:
        text = f"{p['ref']} ({p['detail']})" if p["why"] in ("boundary", "room") else p["ref"]
        out.setdefault(p["why"], []).append(text)
    return out


def _leaf(lf: Mapping[str, Any], add: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "leaf": lf["leaf"],
        "seed": lf["seed"],
        "add": [" ".join(x for x in (a["ref"], a["via"], a.get("on")) if x) for a in add],
    }
    if lf.get("new"):
        out["new"] = True
    return out


def _graph(gr: Mapping[str, Any], add: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "leaf": gr["leaf"],
        "master": gr["master"],
        "add": [f"{a['ref']} {a['why']}" + ("" if a["conf"] == "high" else f" ~{a['conf']}") for a in add],
    }


def _mirror(m: Mapping[str, Any], pairs: Sequence[Sequence[str]]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "mirror": m["mirror"],
        "of": m["of"],
        "by": m["by"],
        "pairs": " ".join(f"{a}={b}" for a, b in pairs),
    }
    if m.get("skipped"):
        out["skipped"] = list(m["skipped"])
    return out
