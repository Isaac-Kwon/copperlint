"""Recall matrix: each perturbation of the ideal test board fires the pattern rule it must, and not the
rules that would mistake it for another defect. Only the pattern rules are compared."""

from __future__ import annotations

import pytest
from pattern_board_builder import board_text, intent, tokens

from copperlint.core.model import Placement
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import load_intent
from copperlint.rules.base import RuleContext
from copperlint.rules.registry import REGISTRY
from copperlint.tools.defects_patterns import perturb

BOARD = parse_board(board_text(placement="ideal"))
ROWS = {name: BOARD.static.index[path] for name, path in tokens().items()}
DOC = load_intent(intent(approved=True))

ARRAY = {"SYM-CHANNEL", "PAT-GRID", "PAT-BLOCK", "PAT-ORDER"}
RULES = (*sorted(ARRAY), "CHAIN-HOP", "FLOW", "BANK-CROSS", "EDGE-PITCH")

# perturbation -> (must fire, must not fire)
MATRIX: dict[str, tuple[set[str], set[str]]] = {
    "P1": (
        {"SYM-CHANNEL"},
        {"PAT-GRID", "PAT-BLOCK", "PAT-ORDER", "CHAIN-HOP", "EDGE-PITCH", "BANK-CROSS", "FLOW"},
    ),
    "P2": ({"PAT-GRID"}, {"SYM-CHANNEL", "PAT-BLOCK", "PAT-ORDER", "CHAIN-HOP"}),
    "P3": ({"PAT-ORDER", "CHAIN-HOP"}, {"SYM-CHANNEL", "PAT-GRID", "PAT-BLOCK"}),
    "P4": ({"PAT-BLOCK", "SYM-CHANNEL"}, {"PAT-GRID", "PAT-ORDER"}),
    "P5": ({"BANK-CROSS"}, ARRAY | {"CHAIN-HOP", "EDGE-PITCH"}),
    "P6": ({"EDGE-PITCH"}, ARRAY | {"CHAIN-HOP"}),
    # R1 is a member of the reference channel, so SYM-CHANNEL may fire on the copies
    "P7": ({"FLOW"}, ARRAY - {"SYM-CHANNEL"}),
    "P8": ({"SYM-CHANNEL"}, {"PAT-ORDER", "CHAIN-HOP"}),
}


def perturbed(kind: str) -> Placement:
    start = BOARD.placement
    poses = {name: (int(start.x[r]), int(start.y[r]), int(start.rot[r])) for name, r in ROWS.items()}
    out = start
    for name, (x, y, rot) in perturb(poses, kind).items():
        if (x, y, rot) != poses[name]:
            out = out.with_pose(ROWS[name], x=x, y=y, rot=rot)
    return out


def fired(placement: Placement) -> set[str]:
    return {
        rule_id
        for rule_id in RULES
        if REGISTRY.get(rule_id).violations(
            BOARD.static, placement, BOARD.routing, DOC, RuleContext(rule_id, 1.0, {})
        )
    }


def test_the_ideal_placement_is_clean() -> None:
    assert fired(BOARD.placement) == set()


_P8_GAP = pytest.mark.xfail(
    strict=True,
    reason="P8 shifts the whole mirror leg rigidly; SYM-CHANNEL measures members about the copy lead, "
    "so only PAT-GRID (copy lead vs the mirrored reference lead) sees it",
)


@pytest.mark.parametrize("kind", [pytest.param(k, marks=[_P8_GAP] if k == "P8" else []) for k in MATRIX])
def test_recall(kind: str) -> None:
    must, must_not = MATRIX[kind]
    got = fired(perturbed(kind))
    assert must <= got, (kind, got)
    assert not must_not & got, (kind, got)


def test_a_rigidly_shifted_mirror_leg_is_reported_by_the_axis_check() -> None:
    assert fired(perturbed("P8")) == {"PAT-GRID"}


def test_a_shifted_member_of_the_mirror_leg_is_reported_by_the_copy_check() -> None:
    row = ROWS["B/RIN"]
    start = BOARD.placement
    moved = start.with_pose(row, y=int(start.y[row]) + 300_000)
    assert fired(moved) == {"SYM-CHANNEL"}
