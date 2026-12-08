"""Who owns a HARD finding: the placer (a movable part is involved) or nobody it can reach.

A part is *fixed* when it carries a frozen reason (lock, intent lock, hold, anchor, edge tab, mechanical,
routed copper, macro with a frozen member). A HARD finding whose every resolvable part is fixed cannot be
removed by any move, so it is reported on its own list and is not counted against the placer. A finding
that names no footprint at all (board level) is listed separately as unattributed and is not counted
either: the placer has no part to move for it.

The acceptance metric is ``movable == 0``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic
from copperlint.solver.place.constraints import Constraints

__all__ = ["HardSplit", "split_hard", "split_violations"]


@dataclass(frozen=True, slots=True)
class HardSplit:
    """HARD findings by owner, each as ``(finding id, rule, refs)`` in report order."""

    movable: tuple[tuple[str, str, tuple[str, ...]], ...]
    fixed_only: tuple[tuple[str, str, tuple[str, ...]], ...]
    unattributed: tuple[tuple[str, str, tuple[str, ...]], ...]

    @property
    def legal(self) -> bool:
        return not self.movable

    def counts(self) -> dict[str, int]:
        return {
            "hard_movable": len(self.movable),
            "hard_fixed_only": len(self.fixed_only),
            "hard_unattributed": len(self.unattributed),
        }


def split_violations(
    static: BoardStatic,
    cons: Constraints,
    hard: Iterable[tuple[str, str, Sequence[str], Sequence[str]]],
) -> HardSplit:
    """``hard`` yields ``(finding id, rule, footprint keys, refs)``."""
    mov: list[tuple[str, str, tuple[str, ...]]] = []
    fix: list[tuple[str, str, tuple[str, ...]]] = []
    una: list[tuple[str, str, tuple[str, ...]]] = []
    for fid, rule, keys, refs in hard:
        rows = [r for k in keys if (r := static.index.get(k)) is not None]
        row = (fid, rule, tuple(refs))
        if not rows:
            una.append(row)
        elif any(not cons.frozen(r) for r in rows):
            mov.append(row)
        else:
            fix.append(row)
    return HardSplit(tuple(mov), tuple(fix), tuple(una))


def split_hard(static: BoardStatic, cons: Constraints, report_body: Mapping[str, Any]) -> HardSplit:
    """Split the HARD findings of a lint report body."""
    return split_violations(
        static,
        cons,
        (
            (str(v["id"]), str(v["rule"]), list(v.get("ids", ())), list(v.get("refs", ())))
            for v in report_body.get("violations", ())
            if v.get("tier") == "HARD"
        ),
    )
