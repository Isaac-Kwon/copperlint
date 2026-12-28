# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""Parameters of the assembly plan. Every default lives here; numbers without a source are (heuristic).

Inside the code lengths are int nm, time int ms and multipliers int permille. The file form (``to_doc`` /
``from_doc``) uses mm, seconds and plain multipliers.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final

from copperlint.core.units import div_round, mm_to_nm, nm_to_mm

STAGES: Final = ("stage", "assemble", "floorplan", "fill")
"""Stages that have a slack multiplier; ``refine`` has no tether."""
EDGES: Final = ("N", "E", "S", "W")

PARAM_DOCS: Final[dict[str, str]] = {
    "slack_mm": "(heuristic) default member slack, mm, 0..50",
    "stage_slack": "(heuristic) slack multiplier per stage (stage, assemble, floorplan, fill), 0..10",
    "staging.at": "auto: beside the outline, except a leaf whose seed is locked or held (built in place); "
    "beside; in_place",
    "staging.side": "side of the outline where staging slots start (E, S, W, N order)",
    "staging.gap_mm": "(heuristic) gap around a staging slot, mm",
    "split.start_parts": "(heuristic) proposer's starting split size of a leaf, parts; the most parts the "
    "fill puts in one leaf; twice it, the most parts outside any leaf a proposed sheet block may hold",
    "split.max_body_share": "(heuristic) widest share of the outline's shorter side a staged body may take; "
    "a proposed sheet block wider than that is split",
    "split.stage_budget": "(heuristic) candidates each placer run of a staging may spend (a work budget: the "
    "step's normal stop, the same on every machine)",
    "split.stage_time_cap_s": "(heuristic) wall-clock safety stop per stage and floor step, seconds; the "
    "work budgets end a step first. A step it cuts is flagged time_capped and is not reproducible. 30 (the "
    "old default) in a plan with no work group is read as 3600",
    "place.k": "(heuristic) candidate sites offered per body",
    "place.sites_max": "(heuristic) cap on tried sites per body",
    "place.settle_budget": "(heuristic) candidates one settle may spend (a work budget)",
    "place.floor_order": "which root goes next after those with a pinned seed or a large part: connected "
    "(the most signal and local-rail pins to what is on the board) or plan (the plan order, the default)",
    "place.part_gap_mm": "(heuristic) courtyard gap the steps ask for between neighbouring parts, mm, room "
    "for a track between them: the base gap of DFA-SPACE while the assembly runs, and for the placer on the "
    "assembled board. Not given: track width plus clearance of the project's Default net class (0.4 without "
    "a project). A value the intent or the rule set gives that rule wins; 0 packs parts edge to edge",
    "work.compact_budget": "(heuristic) candidates the compact step may try; 0 turns the step off",
    "work.fill_budget": "(heuristic) candidates the fill step may spend, at least (a work budget)",
    "work.refine_budget": "(heuristic) candidates each placer run of the refine step may spend, at least (a "
    "work budget)",
    "work.part_budget": "(heuristic) the fill and refine budgets grow to this many candidates per part they "
    "handle",
    "fill_with_slack": "placed bodies stay rigid during fill unless true",
    "interleave": "stage a root's subtree, then place it, before the next root",
    "seed": "base seed of the runner",
    "assemble_min_parts": "(heuristic) movable parts from which the flow offers the assemble stage; a flow "
    "threshold, not part of the plan hash",
    "attach_netlist_glue": "two-pin parts on one seed's signal nets join its leaf (off: they stay out)",
    "variants": "optional placement-candidate request {n 2..8, strategies [names], route_top_k 0..3}; "
    "changes no pose, so it is not part of the plan hash",
    "placement": "trusted: parts on the board are kept as found (a leaf whose seed is on the board or held "
    "is built in place; seeds may be taken by position); untrusted: the placement found is random, so every "
    "part that is not locked is staged fresh and no seed is chosen by its position (locked parts still never "
    "move)",
}

PLACEMENTS: Final = ("trusted", "untrusted")
FLOOR_ORDERS: Final = ("connected", "plan")
_COMPACT_DEFAULT: Final = 20_000
STAGE_SAFETY_CAP_MS: Final = 3_600_000
"""The stage and floor steps' wall-clock safety stop by default (heuristic)."""
OLD_STAGE_CAP_MS: Final = 30_000
"""The stage cap's default before the work budgets: plan files written then carry it
(``Params.old_stage_cap``)."""
OLD_STAGE_CAP_NOTE: Final = "old 30 s stage limit read as the 3600 s safety stop"
"""(heuristic) with the usual 0.2 mm track and clearance a track between two parts needs 0.6 mm from pad to
pad; parts packed courtyard to courtyard leave about 0.5 mm."""
_WORK_DEFAULT: Final = {"fill_budget": 400_000, "refine_budget": 1_000_000, "part_budget": 4000}
"""The ``work`` group's defaults (heuristic: the fill and refine budgets of the runner before they became
parameters)."""


@dataclass(frozen=True, slots=True)
class Params:
    slack_nm: int = 1_000_000
    stage_slack: tuple[tuple[str, int], ...] = (
        ("stage", 0),
        ("assemble", 500),
        ("floorplan", 1000),
        ("fill", 1000),
    )
    staging_at: str = "auto"
    staging_side: str = "E"
    staging_gap_nm: int = 2_000_000
    split_start_parts: int = 12
    split_max_body_share_permille: int = 500
    split_stage_budget: int = 200_000
    split_stage_time_cap_ms: int = STAGE_SAFETY_CAP_MS
    """A safety stop only (was the step's normal stop, 30 s, before the work budgets). The value of the file:
    the runner reads the stop from ``stage_cap_ms``."""
    place_k: int = 5
    place_sites_max: int = 2000
    place_settle_budget: int = 50_000
    place_floor_order: str = "plan"
    """Written and hashed only when not ``plan``."""
    place_part_gap_nm: int | None = None
    """None: the board's track width plus clearance. Written and hashed only when given."""
    work_compact_budget: int = _COMPACT_DEFAULT
    """In the ``work`` group of the file; written and hashed only when not the default, on its own."""
    fill_with_slack: bool = False
    interleave: bool = True
    seed: int = 1
    attach_netlist_glue: bool = False
    work_fill_budget: int = _WORK_DEFAULT["fill_budget"]
    work_refine_budget: int = _WORK_DEFAULT["refine_budget"]
    work_part_budget: int = _WORK_DEFAULT["part_budget"]
    """The ``work`` group: written and hashed only when one differs from these defaults, so plans without it
    keep their bytes and hash."""
    placement: str = "trusted"
    """``untrusted``: the placement found carries no intent (see PARAM_DOCS); written and hashed only then, so
    plans without it keep their bytes and hash."""
    assemble_min_parts: int = 80
    """(heuristic) the flow applies the assemble stage from this many movable parts; not hashed."""
    variants: tuple[int, tuple[str, ...], int] | None = None
    """``(n, strategies, route_top_k)`` of the optional ``variants`` request; written when set, never hashed:
    it changes no pose."""
    old_stage_cap: bool = False
    """The plan file carries ``split.stage_time_cap_s: 30`` and no ``work`` group: the old default that every
    plan written before the work budgets carries, read as the safety stop (``stage_cap_ms``). Not a file
    field: set by ``from_doc``; the file keeps its 30 and its hash. A plan that means 30 s writes the ``work``
    group (``to_doc`` keeps it then) or another value."""
    area_factor_permille: int = field(default=1300, repr=False)
    """(heuristic) courtyard area times this, for the body area estimate (not a file field)."""

    def permille(self, stage: str) -> int:
        return dict(self.stage_slack)[stage]

    @property
    def stage_cap_ms(self) -> int:
        """The stage and floor steps' wall-clock safety stop, ms: ``split_stage_time_cap_ms``, except the old
        default 30 s of a plan written before the work budgets (``old_stage_cap``), read as the default."""
        return STAGE_SAFETY_CAP_MS if self.old_stage_cap else self.split_stage_time_cap_ms

    def work_budget(self, base: int, parts: int) -> int:
        """Candidates a fill or refine placer run over ``parts`` parts may spend: ``base`` (the fill's or the
        refine's budget), or ``work.part_budget`` per part when that is more."""
        return max(base, self.work_part_budget * parts)

    def _work(self) -> dict[str, int]:
        w = {
            "fill_budget": self.work_fill_budget,
            "refine_budget": self.work_refine_budget,
            "part_budget": self.work_part_budget,
        }
        # a stage cap of 30 s with the work group is meant: the group stays (at its defaults too) to say so
        meant_old = self.split_stage_time_cap_ms == OLD_STAGE_CAP_MS and not self.old_stage_cap
        return w if w != _WORK_DEFAULT or meant_old else {}

    def to_doc(self) -> dict[str, Any]:
        """File form, every field explicit, in the order of the contract."""
        return {
            "slack_mm": nm_to_mm(self.slack_nm),
            "stage_slack": {k: v / 1000 for k, v in self.stage_slack},
            "staging": {
                "at": self.staging_at,
                "side": self.staging_side,
                "gap_mm": nm_to_mm(self.staging_gap_nm),
            },
            "split": {
                "start_parts": self.split_start_parts,
                "max_body_share": self.split_max_body_share_permille / 1000,
                "stage_budget": self.split_stage_budget,
                "stage_time_cap_s": self.split_stage_time_cap_ms / 1000,
            },
            "place": {
                "k": self.place_k,
                "sites_max": self.place_sites_max,
                "settle_budget": self.place_settle_budget,
                **({"floor_order": self.place_floor_order} if self.place_floor_order != "plan" else {}),
                **(
                    {"part_gap_mm": nm_to_mm(self.place_part_gap_nm)}
                    if self.place_part_gap_nm is not None
                    else {}
                ),
            },
            "fill_with_slack": self.fill_with_slack,
            "interleave": self.interleave,
            "seed": self.seed,
            "attach_netlist_glue": self.attach_netlist_glue,
            **({"placement": self.placement} if self.placement != "trusted" else {}),
            "assemble_min_parts": self.assemble_min_parts,
            **({"work": w} if (w := {**self._work(), **self._compact()}) else {}),
            **({"variants": self._variants_doc()} if self.variants is not None else {}),
        }

    def _variants_doc(self) -> dict[str, Any]:
        n, strategies, top_k = self.variants or (0, (), 0)
        return {"n": n, "strategies": list(strategies), "route_top_k": top_k}

    def _compact(self) -> dict[str, int]:
        n = self.work_compact_budget
        return {"compact_budget": n} if n != _COMPACT_DEFAULT else {}

    def hash_form(self) -> dict[str, Any]:
        """Integers only (nm, ms, permille): the form ``plan_hash`` covers."""
        return {
            "slack": self.slack_nm,
            "stage_slack": dict(self.stage_slack),
            "staging": [self.staging_at, self.staging_side, self.staging_gap_nm],
            "split": [
                self.split_start_parts,
                self.split_max_body_share_permille,
                self.split_stage_budget,
                self.split_stage_time_cap_ms,
            ],
            "place": [
                self.place_k,
                self.place_sites_max,
                self.place_settle_budget,
                *([self.place_floor_order] if self.place_floor_order != "plan" else []),
            ],
            "fill_with_slack": self.fill_with_slack,
            "interleave": self.interleave,
            "seed": self.seed,
            "attach_netlist_glue": self.attach_netlist_glue,
            **({"placement": self.placement} if self.placement != "trusted" else {}),
            **({"work": list(w.values())} if (w := self._work()) else {}),
            **self._compact(),
            **({"part_gap": self.place_part_gap_nm} if self.place_part_gap_nm is not None else {}),
        }


DEFAULT: Final = Params()


class ParamError(ValueError):
    """A parameter is unknown or out of range; ``path`` is the dotted name."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


def _num(v: Any, path: str, lo: float, hi: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ParamError(path, f"must be a number in [{lo}, {hi}]")
    return float(v)


def _int(v: Any, path: str, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ParamError(path, f"must be an integer in [{lo}, {hi}]")
    return v


def _bool(v: Any, path: str) -> bool:
    if not isinstance(v, bool):
        raise ParamError(path, "must be true or false")
    return v


def _map(v: Any, path: str, allowed: tuple[str, ...]) -> Mapping[str, Any]:
    if not isinstance(v, Mapping):
        raise ParamError(path, "must be an object")
    for k in v:
        if k not in allowed:
            raise ParamError(f"{path}.{k}", "unknown parameter")
    return v


def _permille(x: float) -> int:
    return div_round(round(x * 1_000_000), 1000)


VARIANT_STRATEGIES_MAX: Final = 8
_STRATEGY_RE: Final = re.compile(r"^[a-z][a-z0-9_]{0,23}$")


def _variants(v: Any) -> tuple[int, tuple[str, ...], int]:
    s = _map(v, "params.variants", ("n", "strategies", "route_top_k"))
    n = _int(s.get("n", 4), "params.variants.n", 2, 8)
    top_k = _int(s.get("route_top_k", 2), "params.variants.route_top_k", 0, 3)
    names = s.get("strategies", [])
    if not isinstance(names, list) or len(names) > VARIANT_STRATEGIES_MAX:  # pyright: ignore[reportUnknownArgumentType]
        raise ParamError("params.variants.strategies", f"must be a list of at most {VARIANT_STRATEGIES_MAX}")
    for i, name in enumerate(names):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if not isinstance(name, str) or not _STRATEGY_RE.match(name):
            raise ParamError(f"params.variants.strategies[{i}]", "must be a strategy name")
    return n, tuple(names), top_k  # pyright: ignore[reportUnknownArgumentType]


def _work_group(top: Mapping[str, Any]) -> bool:
    """The file has a ``work`` group with more than the compact budget (which says nothing about the cap)."""
    w = top.get("work")
    return "work" in top and not (isinstance(w, Mapping) and list(w) == ["compact_budget"])  # pyright: ignore[reportUnknownArgumentType]


def from_doc(doc: Any, base: Params = DEFAULT) -> Params:
    """Read the ``params`` mapping of the file (mm, s, plain multipliers) over ``base``; ``ParamError`` on
    an unknown name or a value out of range."""
    if doc is None:
        return base
    top = _map(
        doc,
        "params",
        (
            "slack_mm",
            "stage_slack",
            "staging",
            "split",
            "place",
            "fill_with_slack",
            "interleave",
            "seed",
            "attach_netlist_glue",
            "placement",
            "assemble_min_parts",
            "work",
            "variants",
        ),
    )
    p = base
    if "slack_mm" in top:
        p = replace(p, slack_nm=mm_to_nm(_num(top["slack_mm"], "params.slack_mm", 0, 50)))
    if "stage_slack" in top:
        ss = _map(top["stage_slack"], "params.stage_slack", (*STAGES, "refine"))
        if "refine" in ss and ss["refine"] not in ("none", None):
            raise ParamError("params.stage_slack.refine", "refine has no tether; omit it or use none")
        cur = dict(p.stage_slack)
        for k in STAGES:
            if k in ss:
                cur[k] = _permille(_num(ss[k], f"params.stage_slack.{k}", 0, 10))
        p = replace(p, stage_slack=tuple((k, cur[k]) for k in STAGES))
    if "staging" in top:
        s = _map(top["staging"], "params.staging", ("at", "side", "gap_mm"))
        if "at" in s:
            if s["at"] not in ("auto", "beside", "in_place"):
                raise ParamError("params.staging.at", "must be auto, beside or in_place")
            p = replace(p, staging_at=s["at"])
        if "side" in s:
            if s["side"] not in EDGES:
                raise ParamError("params.staging.side", "must be N, E, S or W")
            p = replace(p, staging_side=s["side"])
        if "gap_mm" in s:
            p = replace(p, staging_gap_nm=mm_to_nm(_num(s["gap_mm"], "params.staging.gap_mm", 0, 100)))
    if "split" in top:
        s = _map(
            top["split"],
            "params.split",
            ("start_parts", "max_body_share", "stage_budget", "stage_time_cap_s"),
        )
        if "start_parts" in s:
            p = replace(p, split_start_parts=_int(s["start_parts"], "params.split.start_parts", 2, 200))
        if "max_body_share" in s:
            share = _num(s["max_body_share"], "params.split.max_body_share", 0.05, 1)
            p = replace(p, split_max_body_share_permille=_permille(share))
        if "stage_budget" in s:
            p = replace(
                p, split_stage_budget=_int(s["stage_budget"], "params.split.stage_budget", 1, 10_000_000)
            )
        if "stage_time_cap_s" in s:
            cap = _num(s["stage_time_cap_s"], "params.split.stage_time_cap_s", 0.1, 3600)
            p = replace(p, split_stage_time_cap_ms=round(cap * 1000))
    if "place" in top:
        s = _map(
            top["place"], "params.place", ("k", "sites_max", "settle_budget", "floor_order", "part_gap_mm")
        )
        if "k" in s:
            p = replace(p, place_k=_int(s["k"], "params.place.k", 1, 10))
        if "sites_max" in s:
            p = replace(p, place_sites_max=_int(s["sites_max"], "params.place.sites_max", 1, 1_000_000))
        if "settle_budget" in s:
            p = replace(
                p, place_settle_budget=_int(s["settle_budget"], "params.place.settle_budget", 1, 10_000_000)
            )
        if "floor_order" in s:
            if s["floor_order"] not in FLOOR_ORDERS:
                raise ParamError("params.place.floor_order", "must be connected or plan")
            p = replace(p, place_floor_order=s["floor_order"])
        if "part_gap_mm" in s:
            p = replace(
                p, place_part_gap_nm=mm_to_nm(_num(s["part_gap_mm"], "params.place.part_gap_mm", 0, 5))
            )
    if "work" in top:
        s = _map(
            top["work"], "params.work", ("fill_budget", "refine_budget", "part_budget", "compact_budget")
        )
        if "compact_budget" in s:
            n = _int(s["compact_budget"], "params.work.compact_budget", 0, 100_000_000)
            p = replace(p, work_compact_budget=n)
        if "fill_budget" in s:
            p = replace(p, work_fill_budget=_int(s["fill_budget"], "params.work.fill_budget", 1, 100_000_000))
        if "refine_budget" in s:
            p = replace(
                p, work_refine_budget=_int(s["refine_budget"], "params.work.refine_budget", 1, 100_000_000)
            )
        if "part_budget" in s:
            p = replace(p, work_part_budget=_int(s["part_budget"], "params.work.part_budget", 0, 1_000_000))
    for name in ("fill_with_slack", "interleave", "attach_netlist_glue"):
        if name in top:
            p = replace(p, **{name: _bool(top[name], f"params.{name}")})
    if "assemble_min_parts" in top:
        p = replace(
            p,
            assemble_min_parts=_int(top["assemble_min_parts"], "params.assemble_min_parts", 1, 100_000),
        )
    if "placement" in top:
        if top["placement"] not in PLACEMENTS:
            raise ParamError("params.placement", "must be trusted or untrusted")
        p = replace(p, placement=top["placement"])
    if "seed" in top:
        p = replace(p, seed=_int(top["seed"], "params.seed", 0, 2_147_483_647))
    if "variants" in top:
        p = replace(p, variants=_variants(top["variants"]))
    # every plan written before the work budgets carries the old 30 s stage cap and no work group: that 30 was
    # the default, not a choice, and it now cuts the steps of a big board (read as the safety stop)
    return replace(p, old_stage_cap=p.split_stage_time_cap_ms == OLD_STAGE_CAP_MS and not _work_group(top))
