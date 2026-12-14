"""The plan spec of ``start: sheets``: one group per schematic sheet instance with parts. Pure.

Groups nest as the sheets do below the root. The root sheet is the exception: its parts form ``sh-root``, a
root group beside the top-level sheets (one group over the whole board would be one rigid body). A sheet
without child sheets is ``block: true``, so the fill may form leaves inside it. Board-only parts have no
sheet and stay loose.
"""

from __future__ import annotations

import re
from typing import Any, Final

from copperlint.core.model import BoardStatic
from copperlint.intent.assembly import domain, model
from copperlint.intent.assembly.tree import listed_parent, sheet_label, sheet_parts

ID_MAX: Final = 48
ROOT_ID: Final = "sh-root"
_BAD: Final = re.compile(r"[^A-Za-z0-9_.:-]")


def _sheet_group_id(name: str, path: str, taken: set[str]) -> str:
    """``sh-<slug of the sheet name>``; on a clash or without a name, ``sh-<uuid8>`` of the sheet."""
    slug = _BAD.sub("-", name.replace("/", "."))
    gid = f"sh-{slug}"[:ID_MAX]
    if not slug or gid in taken:
        base = _BAD.sub("-", f"sh-{path.rsplit('/', 1)[-1][:8]}")
        gid, n = base, 2
        while gid in taken:
            gid, n = f"{base}-{n}", n + 1
    return gid


def sheet_spec(static: BoardStatic) -> dict[str, Any]:
    """The planner spec (``author``); its ``groups`` are empty for a board without schematic parts."""
    fps = static.footprints
    by = sheet_parts(static)
    taken = {ROOT_ID}
    groups: dict[str, dict[str, Any]] = {}
    depth: dict[str, int] = {}
    roots: list[dict[str, Any]] = []
    for i, path in enumerate(sorted(by)):  # a parent's path sorts before its children's
        rows = by[path]
        name = sheet_label(static, rows)
        gid = _sheet_group_id(name, path, taken) if path else ROOT_ID
        taken.add(gid)
        group: dict[str, Any] = {
            "id": gid,
            "label": name[: model.LABEL_MAX],
            "kind": "block",
            "domain": domain.sheet_domain(fps[rows[0]]),
            "order": min(i * 10, 9999),
            # a symbol path of a very deep sheet is over the spec's token limit: the reference then
            "members": [fps[r].key if len(fps[r].key) <= model.TOKEN_MAX else fps[r].ref for r in rows],
        }
        groups[path] = group
        up = listed_parent(path, by)
        while up and depth[up] >= model.MAX_DEPTH - 1:  # leave room for the fill's leaves
            up = listed_parent(up, by)
        if up:  # never the root sheet ("")
            depth[path] = depth[up] + 1
            groups[up].setdefault("children", []).append(group)
        else:
            depth[path] = 0
            roots.append(group)
    for group in groups.values():
        if "children" not in group:
            group["block"] = True
    return {"groups": roots}
