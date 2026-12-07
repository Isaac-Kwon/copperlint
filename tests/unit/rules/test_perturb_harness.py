"""The perturbation harness itself: transforms are geometrically right, and it catches a rule that lies."""

from __future__ import annotations

import pytest
from golden_slices import committed_boards
from perturb import (
    check_invariants,
    invariants_of,
    mirror,
    move_far,
    rename_refs,
    rotate90,
    translate,
)
from sample_rules import MinDistance, Spread, make_board

from copperlint.core.geometry import courtyards_on_board, pad_box_on_board
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.registry import CatalogEntry, Registry, RuleSet

CATALOG = (CatalogEntry("TEST-MINDIST", "HARD", "placement", "M1", "implemented"),)


def _ruleset(*rules: object) -> RuleSet:
    reg = Registry()
    for r in rules:
        reg.register(r)  # type: ignore[arg-type]
    return RuleSet.from_registry(reg, CATALOG, "0.1.0")


def _boxes(model, i):  # noqa: ANN001, ANN202
    static, pl, _ = model
    fp = static.footprints[i]
    out = [
        pad_box_on_board(p, int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]), int(pl.side[i])).pts for p in fp.pads
    ]
    cy = courtyards_on_board(static, pl, i)
    return out, [p.pts for side in cy for p in side]


@pytest.mark.parametrize("name", sorted(committed_boards()))
def test_transforms_move_world_geometry_as_claimed(name: str) -> None:
    r = load_board(committed_boards()[name])
    model = (r.static, r.placement, r.routing)
    cases = {
        "rotate90": (rotate90(model), lambda x, y: (y, -x)),
        "mirror": (mirror(model), lambda x, y: (-x, y)),
        "translate": (translate(model, 1_000_000, -2_000_000), lambda x, y: (x + 1_000_000, y - 2_000_000)),
    }
    step = max(1, len(r.static.footprints) // 25)
    for label, (moved, f) in cases.items():
        for i in range(0, len(r.static.footprints), step):
            pads0, courts0 = _boxes(model, i)
            pads1, courts1 = _boxes(moved, i)
            for a, b in zip(pads0 + courts0, pads1 + courts1, strict=True):
                want = sorted(f(int(x), int(y)) for x, y in a)
                got = sorted((int(x), int(y)) for x, y in b)
                assert len(want) == len(got)
                for (wx, wy), (gx, gy) in zip(want, got, strict=True):
                    assert abs(wx - gx) <= 2 and abs(wy - gy) <= 2, (label, name, i)


def test_rename_keeps_prefix_and_keys() -> None:
    static, pl, rt = make_board(4)
    (s2, _, _), mapping = rename_refs((static, pl, rt))
    assert mapping["R0"] == "R1000"
    assert [f.key for f in s2.footprints] == [f.key for f in static.footprints]


def test_move_far_leaves_others() -> None:
    static, pl, rt = make_board(4)
    _, pl2, _ = move_far((static, pl, rt), 2)
    assert int(pl2.x[2]) > int(pl.x.max()) + 100_000_000
    assert [int(v) for i, v in enumerate(pl2.x) if i != 2] == [int(v) for i, v in enumerate(pl.x) if i != 2]


class _AllInvariant(MinDistance):
    invariants = frozenset({"translation", "rotation90", "mirror", "rename", "local"})


class _Liar(MinDistance):
    """Claims translation invariance but depends on absolute position."""

    invariants = frozenset({"translation"})

    def violations(self, static, placement, routing, intent, ctx):  # noqa: ANN001, ANN201
        return [v for v in super().violations(static, placement, routing, intent, ctx) if v.at[0] > 0]


def test_honest_rule_passes_every_perturbation() -> None:
    model = make_board(10)
    rule = _AllInvariant()
    assert check_invariants(model, _ruleset(rule), rule) == []


def test_default_invariants_are_translation_and_rename() -> None:
    assert invariants_of(MinDistance()) == frozenset({"translation", "rename"})
    assert invariants_of(Spread()) == frozenset({"translation", "rename"})


def test_lying_rule_is_caught() -> None:
    model = make_board(10)
    rule = _Liar()
    assert check_invariants(model, _ruleset(rule), rule), "translation should change which findings exist"


def test_unknown_kind_is_rejected() -> None:
    class Bad(MinDistance):
        invariants = frozenset({"warp"})

    with pytest.raises(ValueError):
        invariants_of(Bad())
