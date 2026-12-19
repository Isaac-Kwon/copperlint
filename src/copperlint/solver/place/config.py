"""Placer configuration: one frozen record, with defaults, validation and a stable hash."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any, Literal

from copperlint.solver.place.fence import FenceSpec

Mode = Literal["improve", "readjust", "scratch"]
LogLevel = Literal["stages", "accepted"]
MODES: tuple[str, ...] = ("improve", "readjust", "scratch")


@dataclass(frozen=True, slots=True)
class BodySpec:
    """A staged body: ``members`` (footprint keys) move rigidly about ``lead``. Config, never intent."""

    id: str
    lead: str
    members: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PlaceConfig:
    """Every knob of a run. Budgets are counts, so a result depends only on inputs and ``seed``."""

    mode: Mode = "improve"
    seed: int = 1
    held: tuple[str, ...] = ()
    """Footprint keys, uuids or references that are in use elsewhere and must not move."""
    move_mechanical: bool = False
    move_routed: bool = False
    snap_anchors: bool = True
    allow_side: bool = False
    anneal: bool = False
    deferred: tuple[str, ...] = ()
    """Rule ids evaluated lazily like deferred rules even if they declare no ``every_n``."""
    shaping_scale: float = 1.0
    legalise_passes: int = 8
    legalise_max_candidates: int = 2000
    nearest_site: bool = False
    """The legaliser's site search keeps looking at finer ring spacings for a nearer site after a coarser one
    found a site (slower; the assembler's refine step sets it)."""
    polish_max_passes: int = 20
    polish_soft_fixes: bool = True
    """The polish fix pass also walks the SOFT findings' fix actions. Off: only the HARD findings' (a full
    evaluation of every SOFT rule per pass is the main cost of a short scoped run on a large board, and a
    body settle almost never accepts a SOFT fix; its probes still price every SOFT rule exactly)."""
    max_candidates: int = 2_000_000
    """Global cap on candidate evaluations over the whole run (the ``--budget`` of the command line)."""
    initial_share: float = 0.4
    """Largest share of ``max_candidates`` the constructive start may spend; the legalise stage that follows
    gets the rest, so a hard start cannot starve it."""
    qp_iterations: int = 100
    anneal_levels: int = 60
    anneal_moves_per_row: int = 400
    alpha: float = 0.9
    log_level: LogLevel = "stages"
    time_cap_s: float | None = None
    max_parts_per_step: int = 20
    lock_packed_groups: bool = False
    drift_check: Literal["stage", "final", "off"] = "stage"
    """Full re-evaluation compared with the running key: after every stage, only after the last, or never.
    Full evaluation of CROSS takes tens of seconds on 300 densely connected parts."""
    scope: tuple[str, ...] | None = None
    """Footprint keys that may move; ``None`` = all. Other rows are frozen as ``out_of_scope``."""
    tethers: tuple[tuple[str, int, int, int], ...] = ()
    """``(key, x_nm, y_nm, radius_nm)`` board-local: the row's origin stays within the radius of the point
    (a row that starts outside may only move toward it). Radius 0 also keeps the rotation."""
    bodies: tuple[BodySpec, ...] = ()
    """Rigid bodies for the macro phase; derived into macro groups, never a finding (no PROX-GROUP)."""
    fences: tuple[FenceSpec, ...] = ()
    """Regions the members' courtyards stay in (``fence``): a search restriction like a tether, never a
    finding. A row in several fences takes the first by id."""

    route_score: bool = False
    """Also count the connections a coarse route leaves open at the result (``route_score``), to rank seeds.
    It never moves a part and is no part of the lint."""
    route_score_pitch_nm: int = 500_000
    """Heuristic: grid pitch of the coarse route."""
    route_score_budget: int = 500_000
    """Cap on the coarse route's search expansions, a count, so the score is deterministic."""

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"unknown mode {self.mode!r}")
        if self.drift_check not in ("stage", "final", "off"):
            raise ValueError(f"unknown drift_check {self.drift_check!r}")
        if self.log_level not in ("stages", "accepted"):
            raise ValueError(f"unknown log level {self.log_level!r}")
        for name in (
            "legalise_passes",
            "legalise_max_candidates",
            "polish_max_passes",
            "max_candidates",
            "qp_iterations",
            "anneal_levels",
            "anneal_moves_per_row",
            "max_parts_per_step",
            "route_score_pitch_nm",
            "route_score_budget",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if not 0.0 < self.alpha < 1.0:
            raise ValueError("alpha must lie in (0, 1)")
        if not 0.0 < self.initial_share <= 1.0:
            raise ValueError("initial_share must lie in (0, 1]")
        if self.shaping_scale < 0.0:
            raise ValueError("shaping_scale must be >= 0")
        for t in self.tethers:
            if len(t) != 4 or t[3] < 0:
                raise ValueError("a tether is (key, x_nm, y_nm, radius_nm) with radius_nm >= 0")
        if len({t[0] for t in self.tethers}) != len(self.tethers):
            raise ValueError("a row has at most one tether")
        if len({b.id for b in self.bodies}) != len(self.bodies):
            raise ValueError("body ids must be unique")
        for f in self.fences:
            if len(f.points) < 3:
                raise ValueError("a fence needs at least 3 points")

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["held"] = sorted(self.held)
        d["deferred"] = sorted(self.deferred)
        # new fields appear only when used, so the hash of an unscoped run is what it was before
        if self.scope is None:
            del d["scope"]
        else:
            d["scope"] = sorted(set(self.scope))
        if not self.tethers:
            del d["tethers"]
        else:
            d["tethers"] = sorted(list(t) for t in self.tethers)
        if not self.route_score:
            del d["route_score"], d["route_score_pitch_nm"], d["route_score_budget"]
        if self.polish_soft_fixes:
            del d["polish_soft_fixes"]
        if not self.bodies:
            del d["bodies"]
        else:
            d["bodies"] = sorted(
                ({"id": b.id, "lead": b.lead, "members": sorted(b.members)} for b in self.bodies),
                key=lambda b: b["id"],
            )
        if not self.fences:
            del d["fences"]
        else:
            d["fences"] = sorted(
                (
                    {"id": f.id, "points": [list(p) for p in f.points], "members": sorted(f.members)}
                    for f in self.fences
                ),
                key=lambda f: f["id"],
            )
        return d

    def config_hash(self) -> str:
        blob = json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":")).encode()
        return "sha256:" + hashlib.sha256(blob).hexdigest()
