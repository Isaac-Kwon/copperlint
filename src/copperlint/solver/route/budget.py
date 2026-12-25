"""Work-unit budget of the routing stages: the Python twin of the kernel's ``opt`` module, same integers.

One unit is one A* expansion. A ``Budget`` is the pool; ``split`` cuts a ``Stage`` out of it, a share (in
thousandths) of what is left at that moment. ``left == -1`` is unlimited: every stage cut from it is unlimited
too and nothing is given back.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ["I64_MAX", "LNS_CAP", "SHARES", "Budget", "Stage"]

SHARES: Final = {"negotiate": 600, "legal": 500, "ripup": 800, "retry": 500, "joins": 1000}
"""Heuristic: share of the units left, in thousandths, that each stage takes (no source; recalibrated from
benchmarks)."""


I64_MAX: Final = (1 << 63) - 1
"""The kernel's integer ceiling; a cap computed from unit counts is clamped to it, as the kernel does."""

LNS_CAP: Final = 5000
"""Heuristic (no source): on an unlimited run the LNS stage may spend this many thousandths of the units the
negotiate and legal stages spent (kernel params word 29; 0 = no cap). Bounded runs keep the share rule.
The bound holds for both LNS pools: the units of the first call (ripup) and the units of the exact-check
rounds that follow it (retry) are each at most ``LNS_CAP * (negotiate + legal) // 1000``. With zones the
negotiate units count with the units of the searches selective rip-up skipped (what each skipped net's last
search spent), so the cap does not shrink with the units that rip-up saves.
5000 is a runaway guard, not a tuned value: with the exact-check rounds capped too, the 20-part board
needs about 4800 to keep its last connection (4000 loses it), the 43-part one about 2150 in its first call.
The value is to be chosen from 1000, 2000 and 4000 measured on seeds 0..4 on a quiet machine, as the smallest
that loses no completion."""


@dataclass(slots=True)
class Stage:
    cap: int
    """Units the stage may spend; -1 is unlimited."""
    used: int = 0

    def spend(self, n: int) -> bool:
        """Spend ``n`` units. When they do not fit nothing is spent and the answer is False."""
        if n < 0 or (self.cap >= 0 and self.used + n > self.cap):
            return False
        self.used += n
        return True

    def left(self) -> int:
        """What a search may still use (-1: unlimited)."""
        return -1 if self.cap < 0 else self.cap - self.used

    def exhausted(self) -> bool:
        """A bounded stage with nothing left."""
        return self.cap >= 0 and self.left() <= 0


@dataclass(slots=True)
class Budget:
    left: int = -1
    """Units left; -1 is unlimited."""

    def __post_init__(self) -> None:
        self.left = max(self.left, -1)

    def split(self, permille: int) -> Stage:
        """A stage of ``permille`` / 1000 of what is left (floor); the share leaves the budget."""
        if self.left < 0:
            return Stage(-1)
        cap = self.left * min(max(permille, 0), 1000) // 1000
        self.left -= cap
        return Stage(cap)

    def give_back(self, stage: Stage) -> None:
        """What the stage did not spend returns to the budget."""
        if self.left >= 0 and stage.cap >= 0:
            self.left += stage.cap - stage.used
