"""A person's corrections of the board facts (approved ``fact_overrides`` entries of the intent).

The facts extractor asks here for one value of one net or part and uses it in place of its own, so everything
derived from that value (planes, decap candidates, crystals) follows. Only entries a person approved count.
Nets, pins and connectivity are never changed. Pure.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from copperlint.core.model import BoardStatic
from copperlint.intent.approval import is_human
from copperlint.intent.components import PACKAGE_CLASSES
from copperlint.intent.entries import as_list, as_map, is_in_force
from copperlint.rules.tokens import resolve_token

NET_FIELDS: Final = ("plane_net", "net_kind")
PART_FIELDS: Final = ("decap_class", "role", "package_class", "height_mm")
FIELDS: Final = (*NET_FIELDS, *PART_FIELDS)
CHOICES: Final[dict[str, tuple[Any, ...]]] = {
    "plane_net": (True, False),
    "net_kind": ("ground", "power", "signal"),
    "decap_class": ("decap", "bulk", "other"),
    "role": (
        "ic",
        "passive",
        "connector",
        "crystal",
        "diode",
        "transistor",
        "inductor",
        "mechanical",
        "test_point",
        "other",
        "unknown",
    ),
    "package_class": tuple(PACKAGE_CLASSES),
}
"""Allowed values per field; ``height_mm`` takes any number above 0."""


def valid_value(field: str, value: object) -> bool:
    if field == "height_mm":
        return not isinstance(value, bool) and isinstance(value, int | float) and 0 < value < 10_000
    if field == "plane_net":
        return isinstance(value, bool)
    return isinstance(value, str) and value in CHOICES.get(field, ())


def evidence(entry_id: str) -> str:
    return f"override fact_overrides/{entry_id}"


@dataclass(frozen=True, slots=True)
class Override:
    value: Any
    evidence: str


class FactOverrides:
    """``net(name, field)`` and ``part(footprint key, field)``: the override in force, or None."""

    def __init__(self, static: BoardStatic, intent: Mapping[str, Any] | None) -> None:
        self._nets: dict[tuple[str, str], Override] = {}
        self._parts: dict[tuple[str, str], Override] = {}
        doc = intent or {}
        for raw in as_list(doc.get("fact_overrides")):
            entry = as_map(raw)
            field, value = str(entry.get("field", "")), entry.get("value")
            if not is_in_force(entry) or not valid_value(field, value):
                continue
            if not is_human(str(as_map(entry.get("provenance")).get("approved_by", ""))):
                continue
            found = Override(value, evidence(str(entry.get("id", ""))))
            on = as_map(entry.get("on"))
            if field in NET_FIELDS and isinstance(on.get("net"), str):
                self._nets[(str(on["net"]), field)] = found
            elif field in PART_FIELDS and isinstance(on.get("part"), str):
                row = resolve_token(static, doc, str(on["part"]))
                if row is not None:
                    self._parts[(static.footprints[row].key, field)] = found

    def net(self, name: str, field: str) -> Override | None:
        return self._nets.get((name, field))

    def part(self, key: str, field: str) -> Override | None:
        return self._parts.get((key, field))
