"""The zone fields of a routing entry's ``params`` (additive to intent@0), read and checked in one place.

Pure: no board, no rule, no numpy, so the intent linter and the router read the same values.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, cast

MODES: Final = ("off", "cost", "wall")
DEFAULT_MODE: Final = "off"
DEFAULT_ZONE_MULT: Final = 8000
"""A priced cell costs eight base steps, about one via (heuristic)."""
MAX_FACTOR: Final = 1 << 24
"""The kernel's bound for a cost factor (``route.rs``)."""
YIELD_ORDERS: Final = ("analog_first", "faster", "slower", "off")
DEFAULT_YIELD: Final = "analog_first"
COMMIT_ORDERS: Final = ("plan", "quiet_first")
DEFAULT_COMMIT_ORDER: Final = "plan"
SWITCHES: Final = ("on", "off")
DEFAULT_DETOUR_REFERENCE: Final = "on"
MAX_SPEED_RANK: Final = 3


@dataclass(frozen=True, slots=True)
class ZoneParams:
    """The zone fields of ``routing[].params`` (additive to intent@0)."""

    mode: str = DEFAULT_MODE
    wall_min_speed: int = 0
    yield_by_speed: str = DEFAULT_YIELD
    zone_mult: int = DEFAULT_ZONE_MULT
    commit_order: str = DEFAULT_COMMIT_ORDER
    detour_reference: str = DEFAULT_DETOUR_REFERENCE


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def read_zone_params(params: Mapping[str, Any]) -> tuple[ZoneParams, tuple[str, ...]]:
    """The zone fields of one ``params`` mapping and a message per bad value (that field keeps its default).

    ``zone_mode`` is ``off`` / ``cost`` / ``wall``; ``zone_wall_min_speed`` an int 0..3 (foreign nets of a
    lower speed rank get a price, not a wall; 0 walls every foreign net); ``yield_by_speed`` one of
    ``analog_first`` / ``faster`` / ``slower`` / ``off``; ``zone_mult`` an int 0..2^24;
    ``yield_commit_order`` ``plan`` (default: the plan order inside each tier) or ``quiet_first`` (the nets
    that never give way first inside each tier); ``detour_reference`` ``on`` (default) or ``off`` (with a zone
    built, a fast or medium net pays what RET-PATH, RET-VIA and STACK-REF would report where its route leaves
    its reference plane).
    """
    fields: dict[str, object] = {}
    errors: list[str] = []
    mode = params.get("zone_mode")
    if mode is not None:
        if mode in MODES:
            fields["mode"] = mode
        else:
            errors.append(f"zone_mode must be one of {', '.join(MODES)}, got {mode!r}")
    speed = params.get("zone_wall_min_speed")
    if speed is not None:
        if _is_int(speed) and 0 <= int(speed) <= MAX_SPEED_RANK:
            fields["wall_min_speed"] = int(speed)
        else:
            errors.append(f"zone_wall_min_speed must be an integer 0..{MAX_SPEED_RANK}, got {speed!r}")
    order = params.get("yield_by_speed")
    if order is not None:
        if order in YIELD_ORDERS:
            fields["yield_by_speed"] = order
        else:
            errors.append(f"yield_by_speed must be one of {', '.join(YIELD_ORDERS)}, got {order!r}")
    mult = params.get("zone_mult")
    if mult is not None:
        if _is_int(mult) and 0 <= int(mult) <= MAX_FACTOR:
            fields["zone_mult"] = int(mult)
        else:
            errors.append(f"zone_mult must be an integer 0..{MAX_FACTOR}, got {mult!r}")
    commit = params.get("yield_commit_order")
    if commit is not None:
        if commit in COMMIT_ORDERS:
            fields["commit_order"] = commit
        else:
            errors.append(f"yield_commit_order must be one of {', '.join(COMMIT_ORDERS)}, got {commit!r}")
    ref = params.get("detour_reference")
    if ref is not None:
        if ref in SWITCHES:
            fields["detour_reference"] = ref
        else:
            errors.append(f"detour_reference must be one of {', '.join(SWITCHES)}, got {ref!r}")
    return ZoneParams(**fields), tuple(errors)  # type: ignore[arg-type]


def intent_zone_params(
    intent: Mapping[str, Any], *, include_proposed: bool = False
) -> tuple[ZoneParams, tuple[str, ...]]:
    """The zone fields of the intent's routing entries (approved ones, proposed too when asked), merged in
    entry id order like the other ``params`` (the router's plan): where two entries set a field, the one
    with the later id wins."""
    merged: dict[str, Any] = {}
    raw: Any = intent.get("routing") or []
    statuses = ("approved", "proposed") if include_proposed else ("approved",)
    entries = cast("list[Any]", raw) if isinstance(raw, list) else []
    chosen = [
        cast("Mapping[str, Any]", e)
        for e in entries
        if isinstance(e, Mapping) and e.get("status") in statuses  # pyright: ignore[reportUnknownMemberType]
    ]
    for e in sorted(chosen, key=lambda e: str(e.get("id"))):
        p = e.get("params")
        if isinstance(p, Mapping):
            merged.update(cast("Mapping[str, Any]", p))
    return read_zone_params(merged)
