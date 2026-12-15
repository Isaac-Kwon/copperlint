"""Hand placement: which clusters a person places, and the rows that belong to them. Pure.

A cluster's ``placement`` is ``ai`` (the run places it), ``person`` (a person places it and everything under
it in the window; the run never moves its parts) or ``person_inside`` (a person builds the layout, then the
run moves the group as one rigid piece). It is inherited: the cluster's own value, else the nearest
ancestor's, else ``ai`` (``Plan.placement_of``).

A **hand root** is a cluster whose effective placement is not ``ai`` and whose parent's is ``ai`` (or that has
no parent). A hand root and every cluster under it form one **hand group**: one pane, one Done. A child that
says ``ai`` explicitly inside a hand group is staged by the run first and its parts then select as a block.

This module reads a loaded ``Plan`` and the plan's ``progress`` mapping; it changes nothing and imports no
KiCad, network or file module (I-11).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, cast

from copperlint.intent.assembly.model import Cluster, Plan

__all__ = [
    "BODY_INSIDE",
    "BODY_PERSON",
    "agent_fixed_rows",
    "ancestors",
    "body_kind",
    "done_inside_keys",
    "done_person_rows",
    "group_clusters",
    "in_group",
    "group_rows",
    "hand_root_of",
    "hand_roots",
    "held_back",
    "open_roots",
    "open_rows",
    "preorder",
]

BODY_PERSON: Final = "person"
"""``progress.bodies[cid]["hand"]`` of a done ``person`` group: the poses are the person's, held."""
BODY_INSIDE: Final = "inside"
"""``progress.bodies[cid]["hand"]`` of a done ``person_inside`` group: a rigid body the floor moves."""


def preorder(plan: Plan) -> tuple[Cluster, ...]:
    """Clusters depth first, roots and siblings in plan order (``order``, then id)."""
    out: list[Cluster] = []
    roots = sorted((c for c in plan.clusters if c.parent is None), key=lambda c: (c.order, c.id))
    stack = list(reversed(roots))
    while stack:
        c = stack.pop()
        out.append(c)
        kids = [k for k in (plan.cluster(i) for i in c.children) if k is not None]
        stack.extend(reversed(kids))
    return tuple(out)


def hand_roots(plan: Plan) -> tuple[str, ...]:
    """Ids of the hand roots, in plan order."""
    out: list[str] = []
    for c in preorder(plan):
        if plan.placement_of(c.id) == "ai":
            continue
        if c.parent is None or plan.placement_of(c.parent) == "ai":
            out.append(c.id)
    return tuple(out)


def ancestors(plan: Plan, cid: str) -> tuple[str, ...]:
    """Ids above ``cid``, nearest first."""
    out: list[str] = []
    cur = plan.cluster(cid)
    while cur is not None and cur.parent is not None:
        out.append(cur.parent)
        cur = plan.cluster(cur.parent)
    return tuple(out)


def hand_root_of(plan: Plan, cid: str) -> str | None:
    """The hand root of ``cid``'s group (``cid`` itself when it is one); ``None`` for an ``ai`` cluster."""
    if plan.placement_of(cid) == "ai":
        return None
    root = cid
    for up in ancestors(plan, cid):
        if plan.placement_of(up) == "ai":
            break
        root = up
    return root


def in_group(plan: Plan, cid: str) -> bool:
    """``cid`` is in a hand group: it, or a cluster above it, is placed by a person (an ``ai`` child inside
    one counts)."""
    return plan.cluster(cid) is not None and any(
        plan.placement_of(x) != "ai" for x in (cid, *ancestors(plan, cid))
    )


def group_clusters(plan: Plan, root: str) -> tuple[Cluster, ...]:
    """``root`` and every cluster under it, depth first."""
    out: list[Cluster] = []
    stack = [root]
    while stack:
        c = plan.cluster(stack.pop())
        if c is None:
            continue
        out.append(c)
        stack.extend(reversed(c.children))
    return tuple(out)


def group_rows(plan: Plan, root: str) -> tuple[int, ...]:
    """Every resolved member row of ``root``'s subtree (``ai`` children included), ascending."""
    return tuple(sorted({r for c in group_clusters(plan, root) for r in c.rows}))


def open_roots(plan: Plan) -> tuple[str, ...]:
    """Hand roots the person still has to place (status ``todo``), in plan order."""
    return tuple(r for r in hand_roots(plan) if (c := plan.cluster(r)) is not None and c.status == "todo")


def _person_clusters(plan: Plan, root: str) -> tuple[Cluster, ...]:
    """The clusters of the group the person places: ``root`` and its descendants that are not ``ai``."""
    return tuple(c for c in group_clusters(plan, root) if plan.placement_of(c.id) != "ai")


def held_back(plan: Plan) -> frozenset[str]:
    """Cluster ids the run's walk passes over while a hand group is open: each open hand root, the
    descendants of it that are not ``ai`` and every ancestor (their floor needs the group placed)."""
    out: set[str] = set()
    for root in open_roots(plan):
        out.update(c.id for c in _person_clusters(plan, root))
        out.update(ancestors(plan, root))
    return frozenset(out)


def open_rows(plan: Plan) -> frozenset[int]:
    """Rows of the open hand groups the run must not move: those of the clusters the person places (an
    ``ai`` child is staged by the run and so not listed)."""
    return frozenset(r for root in open_roots(plan) for c in _person_clusters(plan, root) for r in c.rows)


def _bodies(progress: Mapping[str, Any] | None) -> dict[str, Any]:
    b = (progress or {}).get("bodies")
    return cast(dict[str, Any], b) if isinstance(b, dict) else {}


def body_kind(progress: Mapping[str, Any] | None, cid: str) -> str | None:
    """``person`` or ``inside`` for a done hand group's body, else ``None``."""
    b = _bodies(progress).get(cid)
    kind = cast(Mapping[str, Any], b).get("hand") if isinstance(b, Mapping) else None
    return kind if kind in (BODY_PERSON, BODY_INSIDE) else None


def done_person_rows(plan: Plan, progress: Mapping[str, Any] | None) -> frozenset[int]:
    """Rows of the done ``person`` groups: the person's poses, held like locks."""
    out: set[int] = set()
    for cid in sorted(_bodies(progress)):
        if body_kind(progress, cid) == BODY_PERSON and plan.cluster(cid) is not None:
            out.update(group_rows(plan, cid))
    return frozenset(out)


def done_inside_keys(progress: Mapping[str, Any] | None) -> frozenset[str]:
    """Footprint keys of the done ``person_inside`` groups and of those a parent body took over (its
    ``rigid`` list): they move only with their body, so fill and refine leave them."""
    out: set[str] = set()
    bodies = _bodies(progress)
    for cid in sorted(bodies):
        b = cast(Mapping[str, Any], bodies[cid])
        if body_kind(progress, cid) == BODY_INSIDE:
            out.update(str(k) for k in b.get("rel", ()))
        out.update(str(k) for k in b.get("rigid", ()))
    return frozenset(out)


def agent_fixed_rows(plan: Plan, progress: Mapping[str, Any] | None) -> frozenset[int]:
    """Rows no agent or placer may move: the open hand groups and the done ``person_inside`` groups."""
    out: set[int] = set(open_rows(plan))
    for cid in sorted(_bodies(progress)):
        if body_kind(progress, cid) == BODY_INSIDE and plan.cluster(cid) is not None:
            out.update(group_rows(plan, cid))
    return frozenset(out)
