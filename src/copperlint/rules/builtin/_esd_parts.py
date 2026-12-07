"""Which parts are line protection, and which may sit before it. Pure name matching; nothing is guessed.

Patterns are heuristics over the library id and the value text (reference prefixes are only a fallback for
fuses and ferrite beads). A part that matches nothing is unclassified, never protection.
"""

from __future__ import annotations

import re
from typing import Final, Literal

Kind = Literal["tvs", "fuse", "ferrite", "cmc"]

# Library id and value text of a transient suppressor or an ESD array. Vendor families:
# Nexperia PESD / PRTR / IP4, Littelfuse SMAJ / SMBJ / SMCJ / SP0 / SRV, ST USBLC / ESDA / ECMF, TI TPD,
# Semtech RClamp / uClamp, onsemi NUP / ESD.
TVS_RE: Final = re.compile(
    r"TVS|ESD|PESD|SMAJ|SMBJ|SMCJ|SMDJ|SMF\d|P6KE|1\.5KE|USBLC|TPD\d|PRTR|RCLAMP|UCLAMP|SRV0|SP0\d{3}|"
    r"IP4\d{3}|NUP\d|PGB\d|ECMF|DT1042|CDSOT|PTVS|TRANSIENT|SURGE",
    re.IGNORECASE,
)
FUSE_RE: Final = re.compile(r"FUSE|POLYFUSE|PTC|RESETTABLE|MF-?MSMF|MF-?USMF", re.IGNORECASE)
FERRITE_RE: Final = re.compile(r"FERRITE|BEAD|BLM\d\d", re.IGNORECASE)
CMC_RE: Final = re.compile(r"CMC|COMMON.?MODE", re.IGNORECASE)
_PREFIX_RE: Final = re.compile(r"^[A-Za-z]+")

PROTECTABLE_ROLES: Final = frozenset({"diode", "ic", "other", "unknown", "transistor"})
"""A protection device is a diode or an array package; passives, connectors and marks never are."""
PASSIVE_ROLES: Final = frozenset({"passive", "inductor", "other", "unknown", "ic"})


def prefix(ref: str) -> str:
    m = _PREFIX_RE.match(ref)
    return m.group(0).upper() if m else ""


def is_protection(ref: str, lib_id: str, value: str, role: str) -> bool:
    """A TVS, ESD array or clamp by library id or value text."""
    del ref
    return role in PROTECTABLE_ROLES and TVS_RE.search(f"{lib_id} {value}") is not None


def series_kind(ref: str, lib_id: str, value: str, role: str) -> Kind | None:
    """A fuse, PTC, ferrite bead or common-mode choke: parts that may sit between a connector and its
    protection on a power net."""
    if role not in PASSIVE_ROLES:
        return None
    text = f"{lib_id} {value}"
    pre = prefix(ref)
    if CMC_RE.search(text):
        return "cmc"
    if FUSE_RE.search(text) or pre in ("F", "FU", "PTC"):
        return "fuse"
    if FERRITE_RE.search(text) or pre in ("FB", "FER"):
        return "ferrite"
    return None
