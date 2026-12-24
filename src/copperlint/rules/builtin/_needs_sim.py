"""Which coupled runs a band rule lists as "needs simulation" instead of passing them silently.

A pair whose coupled length ``x`` is above 0 and at most its allowance ``L`` has no finding. It is listed when
one of two integer tests holds, with ``r = p / q`` the exact fraction of the ``sim_margin_ratio`` parameter
(0 to 1; a value outside is refused as a bad parameter value, so the value applied is the value set):

* ``near_allowance``: ``x * q >= L * (q - p)``, the run is within the margin below the allowance;
* ``sensitive_victim``: the victim net has an approved ``net_signals`` record that
  :func:`~copperlint.rules.builtin._signal.intolerant` flags, and ``x * q >= L * p``. A victim with no record
  never passes this test: without it every coupled pair of a board without records would be listed.

Information only: no cost, no count in the summary, nothing a solver or agent optimises. Pure (I-11).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from copperlint.rules.base import SimItem
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._signal import SignalRec, intolerant

NEAR: Final = "near_allowance"
SENSITIVE: Final = "sensitive_victim"

RATIO_SOURCE: Final = (
    "(heuristic) share of the allowance below it within which a coupled run is listed as needs simulation; "
    "0 lists only a run at the allowance and every coupled run of a sensitive victim, 1 lists every coupled "
    "run; stays heuristic until per-net bandwidth / noise records give a basis"
)
"""Source text of the ``sim_margin_ratio`` parameter of the three band rules."""

HEURISTIC_TAIL: Final = "; stays heuristic until per-net bandwidth / noise records give a basis"
"""Appended to the source text of an allowance parameter of the three band rules."""


def ratio_pq(value: object) -> tuple[int, int]:
    """``sim_margin_ratio`` as an exact fraction ``(p, q)`` between 0 and 1, read from its decimal text. The
    parameter's bounds keep it there; the clamp only guards a caller that builds a context by hand."""
    f = pp.frac(float(value))  # type: ignore[arg-type]
    f = min(max(f, pp.frac(0.0)), pp.frac(1.0))
    return f.numerator, f.denominator


def reasons_of(x: int, allow: int, pq: tuple[int, int], rec: SignalRec | None) -> tuple[str, ...]:
    """The reasons a pair with coupled length ``x`` and allowance ``allow`` is listed (sorted); empty when it
    is not listed, also when ``x`` is 0 or above the allowance."""
    if x <= 0 or x > allow:
        return ()
    p, q = pq
    out: list[str] = []
    if x * q >= allow * (q - p):
        out.append(NEAR)
    if rec is not None and intolerant(rec) and x * q >= allow * p:
        out.append(SENSITIVE)
    return tuple(out)


def item(
    rule: str,
    discriminator: str,
    victim: str,
    aggressor: str,
    layers: Sequence[str],
    x: int,
    allow: int,
    gap: int,
    widths: tuple[int, int],
    at: tuple[int, int],
    why: tuple[str, ...],
    rec: SignalRec | None,
    link: str | None = None,
) -> SimItem:
    return SimItem(
        rule,
        discriminator,
        victim,
        aggressor,
        tuple(layers),
        x,
        allow,
        gap,
        widths,
        at,
        why,
        tuple(sorted(rec.ids)) if rec is not None and SENSITIVE in why else (),
        link,
    )
