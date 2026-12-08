"""Placer configuration: one frozen record, with defaults, validation and a stable hash."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any, Literal

Mode = Literal["improve", "readjust", "scratch"]
LogLevel = Literal["stages", "accepted"]
MODES: tuple[str, ...] = ("improve", "readjust", "scratch")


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
    legalise_passes: int = 3
    legalise_max_candidates: int = 2000
    polish_max_passes: int = 20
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
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if not 0.0 < self.alpha < 1.0:
            raise ValueError("alpha must lie in (0, 1)")
        if not 0.0 < self.initial_share <= 1.0:
            raise ValueError("initial_share must lie in (0, 1]")
        if self.shaping_scale < 0.0:
            raise ValueError("shaping_scale must be >= 0")

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["held"] = sorted(self.held)
        d["deferred"] = sorted(self.deferred)
        return d

    def config_hash(self) -> str:
        blob = json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":")).encode()
        return "sha256:" + hashlib.sha256(blob).hexdigest()
