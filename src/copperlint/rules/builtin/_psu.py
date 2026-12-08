"""Shared by the analog-supply rules (PSU-AN-ORDER, PSU-AN-LDO, PDN-CAPSET): decoupling capacitors of a net,
the pad-to-pad distance of two parts under a pose lookup, and pin tokens to pads. Pure; the module name starts
with an underscore, so the rule loader does not import it."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic
from copperlint.core.units import Nm
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin._prox import pad_centre, pad_distance
from copperlint.rules.builtin._routed import pad_ref_of_pin
from copperlint.rules.builtin._soft_common import Pose

_SERIES = re.compile(r"^(R|FB|L)[A-Za-z]*\d", re.IGNORECASE)


def is_series_part(ref: str) -> bool:
    """Reference prefix of a resistor, ferrite bead or inductor."""
    return bool(_SERIES.match(ref))


def caps_to_ground(
    static: BoardStatic, roles: Mapping[str, str], kinds: Mapping[str, str], net: str
) -> list[tuple[int, int]]:
    """``(row, pad index on net)`` of every capacitor with one pad on ``net`` and another on a ground net.

    A capacitor marked ``dnp`` is not fitted and does not count. File order."""
    out: list[tuple[int, int]] = []
    for row, fp in enumerate(static.footprints):
        if "dnp" in fp.attributes or not mx.is_capacitor(fp.ref, roles.get(fp.key)):
            continue
        mine = [i for i, p in enumerate(fp.pads) if p.net == net]
        other = {p.net for p in fp.pads if p.net is not None and p.net != net}
        if mine and any(kinds.get(n) == "ground" for n in other):
            out.append((row, mine[0]))
    return out


def pin_pad(static: BoardStatic, intent: Mapping[str, Any], token: str) -> PadRef | None:
    ref, _ = pad_ref_of_pin(static, intent, token)
    return ref


def pad_dist(static: BoardStatic, pose: Any, a: PadRef, b: PadRef) -> Nm:  # noqa: ANN401
    """Pad-centre distance of two pads under ``pose`` (through the board when on opposite sides)."""
    qa: Pose = pose[a.fp]
    qb: Pose = pose[b.fp]
    return pad_distance(
        pad_centre(static.footprints[a.fp], a.pad, qa),
        qa[3],
        pad_centre(static.footprints[b.fp], b.pad, qb),
        qb[3],
        static.stackup.board_thickness,
    )
