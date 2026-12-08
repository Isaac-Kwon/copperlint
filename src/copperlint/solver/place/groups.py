"""Groups that move rigidly: approved intent groups, decoupling groups and crystal groups from facts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.geometry import point_to_board
from copperlint.core.model import BoardStatic
from copperlint.solver.place.constraints import Constraints
from copperlint.solver.place.evaluator import Pose


@dataclass(frozen=True, slots=True)
class Group:
    """A set of rows that can move as one body. ``macro`` groups never move any other way."""

    id: str
    kind: str  # "intent" | "decap" | "xtal" | "body"
    lead: int
    members: tuple[int, ...]
    macro: bool = False
    targets: tuple[tuple[int, str | None], ...] = ()
    """``(satellite row, pad number of the lead it serves)`` in packing order."""


def _nearest_d2(
    static: BoardStatic, a: int, pads_a: Sequence[str] | None, pose_a: Pose, b: int, pose_b: Pose
) -> int:
    best: int | None = None
    fa, fb = static.footprints[a], static.footprints[b]
    pa = [p for p in fa.pads if pads_a is None or p.number in pads_a]
    for p in pa:
        ax, ay = point_to_board(p.at, *pose_a)
        for q in fb.pads:
            bx, by = point_to_board(q.at, *pose_b)
            d2 = (ax - bx) ** 2 + (ay - by) ** 2
            if best is None or d2 < best:
                best = d2
    return best if best is not None else 1 << 62


def derive(
    static: BoardStatic,
    facts: Mapping[str, Any],
    cons: Constraints,
    poses: Sequence[Pose],
    decap_limit_nm: int,
    *,
    anywhere: bool = False,
) -> tuple[tuple[Group, ...], tuple[str, ...]]:
    """Groups sorted by id, plus log lines for rows that lost a soft group to an earlier one.

    * intent groups (``macro`` flag, lead);
    * ``decap:<ic key>``: an IC plus the decoupling candidates on one of its listed pins whose pad lies
      within ``decap_limit_nm`` of one of those pins at the given poses (with ``anywhere``, whatever the
      poses: a constructive start has no meaningful distances yet, so the facts decide alone);
    * ``xtal:<crystal key>``: the crystal plus its load capacitors.
    """
    index = static.index
    cand: list[Group] = []
    body_rows = {r for b in cons.bodies for r in b.members}
    for b in cons.bodies:  # bodies first, so an intent macro or soft group never takes their rows
        cand.append(Group(b.id, "body", b.lead, b.members, True))
    for g in cons.groups:
        if g.macro and body_rows.intersection(g.members):
            continue
        cand.append(Group(g.id, "intent", g.lead, g.members, g.macro))
    by_ic: dict[int, dict[int, str | None]] = {}
    for d in facts.get("decap_candidates", ()):
        if d.get("class") != "decap":
            continue
        cap = index.get(str(d["component"]["id"]))
        if cap is None:
            continue
        for pin in d.get("pins", ()):
            ic = index.get(str(pin["id"]))
            if ic is None or ic == cap:
                continue
            limit2 = decap_limit_nm * decap_limit_nm
            if anywhere or _nearest_d2(static, cap, None, poses[cap], ic, poses[ic]) <= limit2:
                by_ic.setdefault(ic, {}).setdefault(cap, str(pin.get("pad")) if pin.get("pad") else None)
    for ic in sorted(by_ic):
        members = tuple(sorted({ic, *by_ic[ic]}))
        tg = tuple((c, by_ic[ic][c]) for c in sorted(by_ic[ic]))
        cand.append(Group(f"decap:{static.footprints[ic].key}", "decap", ic, members, False, tg))
    for c in facts.get("crystals", ()):
        xt = index.get(str(c["component"]["id"]))
        if xt is None:
            continue
        caps = [index[str(k["id"])] for k in c.get("load_caps", ()) if str(k["id"]) in index]
        members = tuple(sorted({xt, *caps}))
        if len(members) > 1:
            tg = tuple((c, None) for c in members if c != xt)
            cand.append(Group(f"xtal:{static.footprints[xt].key}", "xtal", xt, members, False, tg))
    cand.sort(key=lambda g: (g.kind != "body", g.id))
    taken: dict[int, str] = {}
    notes: list[str] = []
    out: list[Group] = []
    for g in cand:
        if g.macro:
            out.append(g)
            for r in g.members:
                taken.setdefault(r, g.id)
            continue
    for g in cand:
        if g.macro:
            continue
        keep: list[int] = []
        for r in g.members:
            owner = taken.get(r)
            if owner is None or owner == g.id:
                taken[r] = g.id
                keep.append(r)
            else:
                notes.append(f"row {static.footprints[r].ref} stays in {owner}, dropped from {g.id}")
        if len(keep) > 1:
            lead = g.lead if g.lead in keep else keep[0]
            out.append(
                Group(g.id, g.kind, lead, tuple(keep), False, tuple(t for t in g.targets if t[0] in keep))
            )
    out.sort(key=lambda g: g.id)
    return tuple(out), tuple(notes)
