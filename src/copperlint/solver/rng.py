"""Deterministic PRNG: xoshiro256** seeded by SplitMix64, pure Python integers.

The stream is a pure function of the seed on every platform and Python version (no ``random`` module, no
numpy generator, whose streams are not guaranteed to stay stable). One instance serves one run and is
consumed in program order only.
"""

from __future__ import annotations

from collections.abc import Sequence

MASK64 = (1 << 64) - 1
_TWO64 = 1 << 64


def splitmix64(state: int) -> tuple[int, int]:
    """One SplitMix64 step: ``(next_state, output)``."""
    state = (state + 0x9E3779B97F4A7C15) & MASK64
    z = state
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
    return state, z ^ (z >> 31)


def _rotl(x: int, k: int) -> int:
    return ((x << k) | (x >> (64 - k))) & MASK64


class Rng:
    """xoshiro256** with state words seeded from ``seed mod 2**64`` through SplitMix64."""

    __slots__ = ("_s",)

    def __init__(self, seed: int) -> None:
        sm = seed % _TWO64
        words: list[int] = []
        for _ in range(4):
            sm, out = splitmix64(sm)
            words.append(out)
        self._s = words

    @classmethod
    def from_state(cls, s0: int, s1: int, s2: int, s3: int) -> Rng:
        """Generator with the given state words (for tests against reference vectors)."""
        r = cls(0)
        r._s = [s0 & MASK64, s1 & MASK64, s2 & MASK64, s3 & MASK64]
        return r

    def next(self) -> int:
        """Next 64-bit output."""
        s = self._s
        result = (_rotl((s[1] * 5) & MASK64, 7) * 9) & MASK64
        t = (s[1] << 17) & MASK64
        s[2] ^= s[0]
        s[3] ^= s[1]
        s[1] ^= s[2]
        s[0] ^= s[3]
        s[2] ^= t
        s[3] = _rotl(s[3], 45)
        return result

    def below(self, n: int) -> int:
        """Uniform integer in ``[0, n)`` by rejection sampling (unbiased)."""
        if n <= 0:
            raise ValueError("n must be positive")
        limit = _TWO64 - (_TWO64 % n)
        while True:
            x = self.next()
            if x < limit:
                return x % n

    def choice_index(self, weights: Sequence[int]) -> int:
        """Index drawn with probability proportional to the non-negative integer ``weights``."""
        total = sum(weights)
        if total <= 0:
            raise ValueError("weights must have a positive sum")
        pick = self.below(total)
        acc = 0
        for i, w in enumerate(weights):
            acc += w
            if pick < acc:
                return i
        raise AssertionError("unreachable")
