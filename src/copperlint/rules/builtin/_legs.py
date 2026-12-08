"""Two routed legs of an analog pair (the nets of a differential input, the two sense lines of a shunt).

The legs are measured like the nets of a differential pair: the copper path between the two parts the longer
net spans, a series part (``A+B``) chaining two nets. Pure helpers for ``SYM-DIFF`` and ``SENSE-PAIR``.
The module name starts with an underscore, so the rule loader does not import it.
"""

from __future__ import annotations

from dataclasses import dataclass

from copperlint.copper import CopperModel
from copperlint.core.model import BoardStatic, Footprint
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import diff_couple as dc


@dataclass(frozen=True, slots=True)
class Legs:
    p: dc.End
    n: dc.End


@dataclass(frozen=True, slots=True)
class _Names:
    p: str
    n: str


def measure_legs(
    model: CopperModel,
    static: BoardStatic,
    ctx: RuleContext,
    rule_id: str,
    key: str,
    p: str,
    n: str,
    between: tuple[int, int] | None = None,
) -> Legs | None:
    """The routes of both legs, or ``None`` after listing why they cannot be measured as unknowns.

    ``between`` (two footprint rows) measures both legs between those two parts, for a pair whose nets
    reach more parts than its ends (a shunt's sense net also runs to the load); without it the legs span
    the two parts the longer net spans."""
    nets = frozenset(x.name for x in static.nets)
    for item in (p, n):
        if not all(part in nets for part in dc.split_chain(item, nets)):
            ctx.unknown(f"{rule_id}:net_missing", f"{item} of {key} is not a net of the board")
            return None
    if between is None:
        ep, en = dc.both_ends(model, _Names(p, n), nets)  # type: ignore[arg-type]  # only p and n are read
    else:
        ep, en = dc.end_between(model, p, n, nets, between)
    for name, e in ((p, ep), (n, en)):
        if isinstance(e, str):
            ctx.unknown(f"{rule_id}:{e}", f"{key}: net {name} cannot be measured ({e})")
            return None
    assert not isinstance(ep, str) and not isinstance(en, str)
    if {r.fp for r in ep.ends} != {r.fp for r in en.ends}:
        ctx.unknown(f"{rule_id}:ends_mismatch", f"{key}: the two legs end on different parts")
        return None
    return Legs(ep, en)


def end_parts(static: BoardStatic, legs: Legs) -> tuple[tuple[str, ...], tuple[str, ...]]:
    fps: list[Footprint] = sorted({static.footprints[r.fp] for r in legs.p.ends}, key=lambda f: f.key)
    return tuple(f.key for f in fps), tuple(f.ref for f in fps)


def end_pins(static: BoardStatic, legs: Legs) -> tuple[str, ...]:
    return tuple(
        f"{static.footprints[r.fp].ref}.{static.footprints[r.fp].pads[r.pad].number}" for r in legs.p.ends
    )
