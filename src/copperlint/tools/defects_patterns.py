"""Known perturbations P1..P8 of the layout pattern test board (LG-8).

Each perturbation changes exactly the poses it names and nothing else, so the recall matrix (LG-AC9) can say
which rule must fire for which defect. The input is a mapping from logical part name (the names of
``tests/pattern_board_builder.py``, e.g. ``"CH3/C1"``, ``"J4"``, ``"RB2"``, ``"B/U"``) to a pose
``(x_nm, y_nm, rot_mdeg)``; the output is a new mapping with the same keys. The input is never mutated.

Lengths are integer nanometres and angles integer millidegrees, as everywhere in the code, so the shifts are
exact.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Final

Pose = tuple[int, int, int]
"""``(x_nm, y_nm, rot_mdeg)`` of one part."""

NM_PER_MM: Final = 1_000_000
ROLES: Final = ("U", "R", "C1", "C2")
PERTURBATIONS: Final = ("P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8")


def _members(channel: int) -> tuple[str, ...]:
    return tuple(f"CH{channel}/{role}" for role in ROLES)


_LEG_B: Final = ("B/U", "B/RIN", "B/RFB", "B/CFB")

NAMED: Final[Mapping[str, tuple[str, ...]]] = {
    "P1": ("CH3/C1",),
    "P2": _members(3),
    "P3": _members(3) + _members(6),
    "P4": ("CH3/C1",),
    "P5": ("RB2", "RB5"),
    "P6": ("J4",),
    "P7": ("CH1/R",),
    "P8": _LEG_B,
}


def _shift(out: dict[str, Pose], name: str, dx: int = 0, dy: int = 0) -> None:
    x, y, rot = out[name]
    out[name] = (x + dx, y + dy, rot)


def _p1(out: dict[str, Pose]) -> None:
    """One non-lead member of channel 3 moves 0.5 mm in x, staying inside the channel box."""
    _shift(out, "CH3/C1", dx=500_000)


def _p2(out: dict[str, Pose]) -> None:
    """All of channel 3 moves 0.3 mm in x, rigidly."""
    for name in _members(3):
        _shift(out, name, dx=300_000)


def _p3(out: dict[str, Pose]) -> None:
    """Channels 3 and 6 swap places in the column, each keeping its own relative poses."""
    delta = out["CH6/U"][1] - out["CH3/U"][1]
    for name in _members(3):
        _shift(out, name, dy=delta)
    for name in _members(6):
        _shift(out, name, dy=-delta)


def _p4(out: dict[str, Pose]) -> None:
    """Channel 3's C1 moves into channel 4's box (2 mm below channel 4's filter capacitor)."""
    x, _, rot = out["CH3/C1"]
    _, y4, _ = out["CH4/C1"]
    out["CH3/C1"] = (x, y4 + 2_000_000, rot)


def _p5(out: dict[str, Pose]) -> None:
    """Bank resistors RB2 and RB5 trade places."""
    out["RB2"], out["RB5"] = out["RB5"], out["RB2"]


def _p6(out: dict[str, Pose]) -> None:
    """Connector J4 moves 0.5 mm along the west edge."""
    _shift(out, "J4", dy=500_000)


def _p7(out: dict[str, Pose]) -> None:
    """Series resistor R1 is placed 1 mm west of connector J1, behind it on the rail side."""
    j1_x, _, _ = out["J1"]
    _, y, rot = out["CH1/R"]
    out["CH1/R"] = (j1_x - 1_000_000, y, rot)


def _p8(out: dict[str, Pose]) -> None:
    """The op-amp leg B (the mirror copy) moves 0.3 mm in y."""
    for name in _LEG_B:
        _shift(out, name, dy=300_000)


_FUNCS: Final[Mapping[str, Callable[[dict[str, Pose]], None]]] = {
    "P1": _p1,
    "P2": _p2,
    "P3": _p3,
    "P4": _p4,
    "P5": _p5,
    "P6": _p6,
    "P7": _p7,
    "P8": _p8,
}


def perturb(poses: Mapping[str, Pose], kind: str) -> dict[str, Pose]:
    """Return a copy of ``poses`` with perturbation ``kind`` applied (``P1`` .. ``P8``).

    Raises ``ValueError`` for an unknown kind and ``KeyError`` when a named part is missing from ``poses``.
    """
    func = _FUNCS.get(kind)
    if func is None:
        raise ValueError(f"unknown perturbation {kind!r}")
    out = dict(poses)
    func(out)
    return out
