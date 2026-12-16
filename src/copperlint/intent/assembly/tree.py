# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
"""The plan and the board's parts as one tree (``get_assembly kind: tree``). Pure.

Rows are one flat list in tree order: each cluster in pre-order (siblings by ``(order, id)``): its row, its
own members (natural ref order, then key), then its children. After the clusters comes the pool, the parts in
no cluster, by ``(sheet path, natural ref, key)`` with the board-only parts last. Every part of the board
appears exactly once, with or without a plan.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from copperlint.core.model import BoardStatic, Footprint
from copperlint.intent.assembly import model
from copperlint.intent.assembly.graph import natural, sheet_name, sheet_path

SHORT_LEN: Final = 8
"""Characters of a sheet id and of a part's short id (the rule of the board digest)."""
ITEMS_SHOWN: Final = 6
_CODE: Final = {"wide": "wide_root"}


def sheet_id(path: str) -> str:
    """The id of the sheet instance at ``path`` (``root`` for the root sheet): the short id of every sheet on
    the path, so the sheets inside a reused sheet differ per instance."""
    return "/".join(s[:SHORT_LEN] for s in path.split("/") if s) or "root"


def short_id(key: str) -> str:
    return key.rsplit("/", 1)[-1].removeprefix("fp:")[:SHORT_LEN]


def sheet_parts(static: BoardStatic) -> dict[str, list[int]]:
    """``sheet path -> rows`` of the parts on each sheet instance (natural ref order). Board-only parts have
    no sheet and are left out."""
    fps = static.footprints
    out: dict[str, list[int]] = {}
    for r, fp in enumerate(fps):
        if fp.symbol_path is not None:
            out.setdefault(sheet_path(fp), []).append(r)
    for rows in out.values():
        rows.sort(key=lambda r: (natural(fps[r].ref), fps[r].key))
    return out


def listed_parent(path: str, listed: Mapping[str, Any]) -> str | None:
    """The nearest ancestor of ``path`` among ``listed``; ``None`` for the root sheet or without one."""
    if not path:
        return None
    anc = path.rsplit("/", 1)[0]
    while anc and anc not in listed:
        anc = anc.rsplit("/", 1)[0]
    return anc if anc in listed else None


def sheet_label(static: BoardStatic, rows: list[int]) -> str:
    """The sheet's name (the first part that carries one)."""
    return next((n for r in rows if (n := sheet_name(static.footprints[r]))), "")


def sheet_table(static: BoardStatic) -> list[dict[str, Any]]:
    """``[{sheet, name, parent, parts}]`` sorted by sheet path, one per sheet with parts of its own."""
    by = sheet_parts(static)
    out: list[dict[str, Any]] = []
    for path in sorted(by):
        up = listed_parent(path, by)
        out.append(
            {
                "sheet": sheet_id(path),
                "name": sheet_label(static, by[path]),
                "parent": None if up is None else sheet_id(up),
                "parts": len(by[path]),
            }
        )
    return out


def check_codes(check_out: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Cluster id to ``{codes, items}`` from a plan check (``plancheck.check_plan``): the row's flags under
    the names of the check's warnings, and ``apart:<n>`` / ``misplaced:<n>`` with their first texts."""
    out: dict[str, dict[str, Any]] = {}
    for row in check_out.get("groups") or ():
        codes: list[str] = []
        items: dict[str, list[str]] = {}
        for flag in row.get("flags") or ():
            if flag.startswith("parts>"):
                codes.append("big_leaf")
            elif flag.startswith("own>"):
                codes.append("big_block")
            else:
                codes.append(_CODE.get(flag) or str(flag))
        for code in ("apart", "misplaced"):
            listed = [str(x) for x in row.get(code) or ()]
            if not listed:
                continue
            more = 0
            if listed[-1].startswith("+"):
                more = int(listed.pop()[1:])
            codes.append(f"{code}:{len(listed) + more}")
            items[code] = listed[:ITEMS_SHOWN]
        if codes:
            out[str(row["id"])] = {"codes": codes, "items": items}
    return out


def _set_fields(row: dict[str, Any]) -> dict[str, Any]:
    """``row`` without its empty fields (zero is a value)."""
    return {k: v for k, v in row.items() if v is not None and v is not False and v not in ("", [], {})}


def _part_row(
    fp: Footprint,
    cluster: str | None,
    member: Mapping[str, Any],
    pkg: str,
    *,
    seed: bool,
    held: bool,
    locked: bool,
    ok: str | bool | None,
    compact: bool,
    ids: bool,
) -> dict[str, Any]:
    head = {"t": "p", "key": fp.key} if ids else {"t": "p", "sid": short_id(fp.key)}
    rest = _set_fields(
        {
            "value": fp.field("Value"),
            "fp": None if compact else fp.lib_id.rsplit(":", 1)[-1],
            "pkg": pkg,
            "tie": member.get("tie"),
            "via": member.get("via"),
            "reason": member.get("reason"),
            "seed": seed,
            "held": held,
            "locked": locked,
            "ok": ok,
        }
    )
    sheet = None if fp.symbol_path is None else sheet_id(sheet_path(fp))
    return {**head, "ref": fp.ref, "in": cluster, "sheet": sheet, **rest}


def build_tree(
    doc: Mapping[str, Any] | None,
    static: BoardStatic,
    facts: Mapping[str, Any],
    *,
    held: frozenset[int],
    locked: frozenset[int],
    check: Mapping[str, Any] | None = None,
    compact: bool = False,
    ids: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """``(head, rows)`` of the plan ``doc`` (``None``: no plan) over the board. ``held`` / ``locked``: rows
    with a copperlint hold / a KiCad or intent lock. ``check``: the plan check's output for this plan.
    ``compact`` leaves out footprint names and check texts; ``ids`` gives full part keys."""
    fps = static.footprints
    plan = None if doc is None else model.normalize(doc, static)
    clusters: dict[str, dict[str, Any]] = {c["id"]: c for c in (plan or {}).get("clusters", [])}
    pkg = {
        str(c.get("id")): str(c.get("package_class") or "")
        for c in facts.get("components") or ()
        if isinstance(c, Mapping)
    }
    ok: dict[str, str | bool] = {
        u["id"]: u.get("reason") or True for u in (plan or {}).get("unassigned_ok") or []
    }
    kids: dict[str | None, list[str]] = {}
    for cid in sorted(clusters, key=lambda x: (clusters[x].get("order", 0), x)):
        kids.setdefault(clusters[cid].get("parent"), []).append(cid)
    codes = {} if check is None else check_codes(check)
    totals: dict[str, int] = {}

    def total(cid: str) -> int:
        if cid not in totals:
            own = sum(1 for m in clusters[cid]["members"] if m["id"] in static.index)
            totals[cid] = own + sum(total(k) for k in kids.get(cid, []))
        return totals[cid]

    rows: list[dict[str, Any]] = []
    grouped: set[int] = set()

    def part(r: int, cid: str | None, member: Mapping[str, Any], seed: bool) -> dict[str, Any]:
        fp = fps[r]
        return _part_row(
            fp,
            cid,
            member,
            pkg.get(fp.key, ""),
            seed=seed,
            held=r in held,
            locked=r in locked,
            ok=None if cid is not None else ok.get(fp.key),
            compact=compact,
            ids=ids,
        )

    def ask_active(cid: str) -> bool:
        """``ask_person`` in effect (own, else the nearest ancestor's) and not under a hand group."""
        ask: bool | None = None
        place: str | None = None
        cur: str | None = cid
        while cur is not None and cur in clusters:
            c = clusters[cur]
            if ask is None:
                ask = c.get("ask_person")
            if place is None:
                place = c.get("placement")
            cur = c.get("parent")
        return bool(ask) and place in (None, "ai")

    def walk(cid: str, depth: int, inherited: str | None) -> None:
        c = clusters[cid]
        seed = (c.get("seed") or {}).get("id")
        mine = [(static.index[m["id"]], m) for m in c["members"] if m["id"] in static.index]
        mine.sort(key=lambda x: (natural(fps[x[0]].ref), fps[x[0]].key))
        flags = codes.get(cid)
        region = c.get("region")
        rows.append(
            _set_fields(
                {
                    "t": "c",
                    "id": cid,
                    "parent": c.get("parent"),
                    "d": depth,
                    "label": c.get("label"),
                    "kind": c.get("kind"),
                    "domain": c.get("domain"),
                    "region": region,
                    "region_eff": None if region is not None else inherited,
                    "order": c.get("order", 0),
                    "status": c.get("status"),
                    "origin": c.get("origin"),
                    "edited_by": c.get("edited_by"),
                    "own": len(mine),
                    "total": total(cid),
                    "slack_mm": c.get("slack_mm"),
                    "seed": next((fps[r].ref for r, m in mine if m["id"] == seed), None),
                    "single": c.get("single"),
                    "pattern": c.get("pattern"),
                    "placement": c.get("placement"),
                    "ask_person": True if ask_active(cid) else None,
                    "check": None if flags is None else flags["codes"],
                    "check_items": None if flags is None or compact else flags["items"],
                }
            )
        )
        for r, m in mine:
            grouped.add(r)
            rows.append(part(r, cid, m, m["id"] == seed))
        for k in kids.get(cid, []):
            walk(k, depth + 1, region if region is not None else inherited)

    for cid in kids.get(None, []):
        walk(cid, 0, None)
    loose = sorted(
        (r for r in range(len(fps)) if r not in grouped),
        key=lambda r: (
            fps[r].symbol_path is None,
            "" if fps[r].symbol_path is None else sheet_path(fps[r]),
            natural(fps[r].ref),
            fps[r].key,
        ),
    )
    rows.extend(part(r, None, {}, False) for r in loose)
    accepted = sum(1 for r in loose if fps[r].key in ok)
    checked: dict[str, Any] | None = None
    if check is not None:
        checked = {
            "warnings": [
                {"code": w["code"], "n": w["n"]}
                for w in check.get("warnings") or ()
                if w["code"] != "unassigned"
            ],
            "unassigned": (check.get("totals") or {}).get("unassigned", 0),
        }
    head: dict[str, Any] = {
        "kind": "tree",
        "plan_hash": None if doc is None else model.plan_hash(doc),
        "doc_hash": None if doc is None else model.doc_hash(doc),
        "review": model.review_view(doc),
        "counts": {
            "clusters": len(clusters),
            "parts": len(fps),
            "grouped": len(grouped),
            "loose": len(loose) - accepted,
            "accepted": accepted,
            "board_only": sum(1 for fp in fps if fp.symbol_path is None),
        },
        "sheets": sheet_table(static),
        "check": checked,
    }
    return head, rows
