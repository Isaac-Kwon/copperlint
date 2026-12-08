"""Translating, turning by 90 degrees or mirroring the whole board leaves every constraint verdict alone
(the entries' board-frame polygons and absolute angles are carried along with the board)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest
from con_support import of_kind, run, scene
from perturb import TRANSLATION, mirror, rotate90, translate

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Routing
from copperlint.core.units import nm_to_mm
from copperlint.rules.base import Violation
from copperlint.rules.registry import REGISTRY

KINDS = ["CON-DIST", "CON-REGION", "CON-SIDE", "CON-ORIENT", "CON-SPREAD", "CON-NET-LEN"]
DX, DY = nm_to_mm(TRANSLATION[0]), nm_to_mm(TRANSLATION[1])


def _pts(entry: dict[str, Any], f: Callable[[float, float], tuple[float, float]]) -> None:
    if entry.get("frame") != "part" and "polygon_mm" in entry:
        entry["polygon_mm"] = [list(f(x, y)) for x, y in entry["polygon_mm"]]


def carry(intent: dict[str, Any], how: str) -> dict[str, Any]:
    """The intent as the transformed board needs it."""
    out = copy.deepcopy(intent)
    for e in out["constraints"]:
        if how == "translate":
            _pts(e, lambda x, y: (round(x + DX, 6), round(y + DY, 6)))
        elif how == "rotate":
            _pts(e, lambda x, y: (y, -x))
            if "allowed_rot_deg" in e:
                e["allowed_rot_deg"] = [(a + 90) % 360 for a in e["allowed_rot_deg"]]
        elif how == "mirror":
            _pts(e, lambda x, y: (-x, y))
            if e.get("frame") == "part":
                e["polygon_mm"] = [[-x, y] for x, y in e["polygon_mm"]]
            if "allowed_rot_deg" in e:
                e["allowed_rot_deg"] = [(-a) % 360 for a in e["allowed_rot_deg"]]
            if "delta_deg" in e:
                e["delta_deg"] = [(-a) % 360 for a in e["delta_deg"]]
    return out


def key(vs: list[Violation]) -> list[tuple[Any, ...]]:
    return sorted((v.ids, v.discriminator, v.measured, v.limit, round(v.cost or 0.0, 12)) for v in vs)


@pytest.mark.parametrize("how", ["translate", "rotate", "mirror"])
@pytest.mark.parametrize("kind", KINDS)
def test_whole_board_transform_keeps_the_verdicts(kind: str, how: str) -> None:
    static, pl, intent = scene()
    sub = of_kind(intent, kind)
    base = key(run(REGISTRY.get(kind), static, pl, intent=sub)[0])
    assert base
    f = {"translate": translate, "rotate": rotate90, "mirror": mirror}[how]
    s2, p2, _ = f((static, pl, Routing()))
    got = key(run(REGISTRY.get(kind), s2, p2, intent=carry(sub, how))[0])
    assert got == base


def test_renaming_references_changes_refs_only() -> None:
    from perturb import rename_refs

    static, pl, intent = scene()
    sub = of_kind(intent, "CON-SPREAD")
    (v,) = run(REGISTRY.get("CON-SPREAD"), static, pl, intent=sub)[0]
    # the entry names parts by symbol path, so a renamed board gives the same ids and numbers
    ids = {fp.ref: fp.key for fp in static.footprints}
    named = copy.deepcopy(sub)
    named["constraints"][0]["components"] = [ids[r] for r in named["constraints"][0]["components"]]
    (model, mapping) = rename_refs((static, pl, Routing()))
    (w,) = run(REGISTRY.get("CON-SPREAD"), model[0], model[1], intent=named)[0]
    assert (w.ids, w.measured, w.limit, w.cost) == (v.ids, v.measured, v.limit, v.cost)
    assert w.refs == tuple(mapping[r] for r in v.refs)


def test_moving_an_uninvolved_part_far_away_changes_nothing() -> None:
    from con_support import move_of, placed

    static, pl, intent = scene()
    sub = of_kind(intent, "CON-SPREAD")  # P4 and P5 are not in the entry
    base = key(run(REGISTRY.get("CON-SPREAD"), static, pl, intent=sub)[0])
    row = next(i for i, f in enumerate(static.footprints) if f.ref == "P5")
    far = placed(pl, move_of(pl, row, x=90_000_000))
    assert key(run(REGISTRY.get("CON-SPREAD"), static, far, intent=sub)[0]) == base
