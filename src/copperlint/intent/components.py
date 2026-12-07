"""Component knowledge: package class, part role and part height. Pure functions, no I/O.

The tables come from ``data/package_classes.yaml`` (loaded elsewhere and passed in as parsed data). Heights
come from the extent of the footprint's 3D model, read elsewhere (``copperlint.io.model3d``); this module
only applies the model transform from the board entry (offset, scale, rotation) to that extent.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.core.model import Footprint
from copperlint.core.units import Nm

PACKAGE_CLASSES: Final = (
    "chip_0201",
    "chip_0402",
    "chip_0603",
    "chip_0805",
    "chip_1206plus",
    "sot",
    "soic",
    "ssop_tssop",
    "qfn_dfn",
    "qfp",
    "bga",
    "dpak",
    "diode_power",
    "electrolytic",
    "inductor_power",
    "crystal",
    "connector",
    "tht_generic",
    "module",
    "mechanical",
    "unknown",
)

PART_ROLES: Final = (
    "regulator",
    "ldo",
    "buck",
    "mcu",
    "opamp",
    "adc",
    "dac",
    "crystal",
    "oscillator",
    "connector",
    "esd_tvs",
    "led",
    "resistor",
    "capacitor",
    "inductor",
    "ferrite",
    "mosfet",
    "diode",
    "other",
)

_ROLE_TARGETS: Final = ("symbol", "value", "ref", "footprint", "pintypes")


# --------------------------------------------------------------------------- package class


@dataclass(frozen=True, slots=True)
class PackageRule:
    cls: str
    pattern: re.Pattern[str]
    on_library: bool = False
    """Match the library nickname instead of the footprint name."""


@dataclass(frozen=True, slots=True)
class PackageTable:
    rules: tuple[PackageRule, ...]


def split_lib_id(lib_id: str) -> tuple[str, str]:
    """``"Lib:Name"`` -> ``("Lib", "Name")``; a bare name has an empty library."""
    lib, sep, name = lib_id.partition(":")
    return (lib, name) if sep else ("", lib_id)


def package_table_from_data(data: Mapping[str, Any]) -> PackageTable:
    """Build the table from the parsed YAML document (key ``package_classes``). Raises ValueError."""
    raw = data.get("package_classes")
    if not isinstance(raw, list) or not raw:
        raise ValueError("package_classes must be a non-empty list")
    rules: list[PackageRule] = []
    for i, entry in enumerate(raw):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if not isinstance(entry, Mapping):
            raise ValueError(f"package_classes[{i}] must be a mapping")
        cls = entry.get("class")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        pattern = entry.get("pattern")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        target = entry.get("target", "name")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if cls not in PACKAGE_CLASSES or not isinstance(pattern, str) or target not in ("name", "lib"):
            raise ValueError(f"package_classes[{i}]: bad class, pattern or target")
        rules.append(PackageRule(str(cls), re.compile(pattern, re.IGNORECASE), target == "lib"))
    return PackageTable(tuple(rules))


def classify_package(lib_id: str, table: PackageTable) -> str:
    """Package class of a footprint library id (``Lib:Name``) or bare name; ``unknown`` if nothing matches."""
    lib, name = split_lib_id(lib_id)
    for rule in table.rules:
        if rule.pattern.search(lib if rule.on_library else name):
            return rule.cls
    return "unknown"


def classify_footprint(fp: Footprint, table: PackageTable) -> str:
    return classify_package(fp.lib_id, table)


# --------------------------------------------------------------------------- part role


@dataclass(frozen=True, slots=True)
class RoleRule:
    role: str
    target: str
    """One of ``symbol``, ``value``, ``ref``, ``footprint``, ``pintypes``."""
    pattern: re.Pattern[str] | None = None
    pintypes: frozenset[str] = frozenset()
    """For target ``pintypes``: all of these must be present among the part's pin types."""


@dataclass(frozen=True, slots=True)
class RoleTable:
    rules: tuple[RoleRule, ...]


def role_table_from_data(data: Mapping[str, Any]) -> RoleTable:
    """Build the table from the parsed YAML document (key ``part_roles``). Raises ValueError."""
    raw = data.get("part_roles")
    if not isinstance(raw, list) or not raw:
        raise ValueError("part_roles must be a non-empty list")
    rules: list[RoleRule] = []
    for i, entry in enumerate(raw):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if not isinstance(entry, Mapping):
            raise ValueError(f"part_roles[{i}] must be a mapping")
        role = entry.get("role")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        targets = [t for t in _ROLE_TARGETS if t in entry]
        if role not in PART_ROLES or len(targets) != 1:
            raise ValueError(f"part_roles[{i}]: need a known role and exactly one match key")
        target = targets[0]
        spec = entry[target]  # pyright: ignore[reportUnknownVariableType]
        if target == "pintypes":
            if not isinstance(spec, list) or not all(isinstance(s, str) for s in spec):  # pyright: ignore[reportUnknownVariableType]
                raise ValueError(f"part_roles[{i}]: pintypes must be a list of strings")
            rules.append(RoleRule(str(role), target, None, frozenset(spec)))  # pyright: ignore[reportUnknownArgumentType]
        else:
            if not isinstance(spec, str):
                raise ValueError(f"part_roles[{i}]: {target} must be a pattern string")
            rules.append(RoleRule(str(role), target, re.compile(spec, re.IGNORECASE)))
    return RoleTable(tuple(rules))


def classify_role(
    table: RoleTable,
    *,
    symbol_lib_id: str | None = None,
    value: str | None = None,
    ref: str | None = None,
    footprint_lib_id: str | None = None,
    pintypes: Iterable[str] = (),
) -> str:
    """Part role from whatever evidence is available; ``other`` if nothing matches. First rule wins."""
    texts = {
        "symbol": symbol_lib_id,
        "value": value,
        "ref": ref,
        "footprint": footprint_lib_id,
    }
    pins = frozenset(pintypes)
    for rule in table.rules:
        if rule.target == "pintypes":
            if rule.pintypes and rule.pintypes <= pins:
                return rule.role
            continue
        text = texts[rule.target]
        if text and rule.pattern is not None and rule.pattern.search(text):
            return rule.role
    return "other"


def classify_footprint_role(fp: Footprint, table: RoleTable, *, symbol_lib_id: str | None = None) -> str:
    """Role of a board footprint using its value and reference fields, pad pin types and library id."""
    return classify_role(
        table,
        symbol_lib_id=symbol_lib_id,
        value=fp.field("Value"),
        ref=fp.ref,
        footprint_lib_id=fp.lib_id,
        pintypes=(p.pintype for p in fp.pads if p.pintype),
    )


# --------------------------------------------------------------------------- height


@dataclass(frozen=True, slots=True)
class ModelTransform:
    """The ``(offset) (scale) (rotate)`` of a board ``(model ...)`` entry: mm, factors, degrees."""

    offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate: tuple[float, float, float] = (0.0, 0.0, 0.0)


IDENTITY: Final = ModelTransform()
Vec3 = tuple[float, float, float]


Mat3 = list[list[float]]


def _rotation_matrix(rot_deg: Vec3) -> Mat3:
    """KiCad order: rotate about X, then Y, then Z (angles in degrees, counter-clockwise)."""
    ax, ay, az = (math.radians(a) for a in rot_deg)
    cx, sx, cy, sy, cz, sz = (
        math.cos(ax),
        math.sin(ax),
        math.cos(ay),
        math.sin(ay),
        math.cos(az),
        math.sin(az),
    )
    rx: Mat3 = [[1, 0, 0], [0, cx, -sx], [0, sx, cx]]
    ry: Mat3 = [[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]
    rz: Mat3 = [[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]]

    def mul(a: Mat3, b: Mat3) -> Mat3:
        return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]

    return mul(rz, mul(ry, rx))


def transformed_top_mm(bbox_min: Vec3, bbox_max: Vec3, transform: ModelTransform = IDENTITY) -> float:
    """Highest z (mm above the board surface) of the model box after scale, rotation and offset.

    Scale is applied first, then rotation, then the offset, like the board's 3D viewer.
    """
    m = _rotation_matrix(transform.rotate)
    top = -math.inf
    for x in (bbox_min[0], bbox_max[0]):
        for y in (bbox_min[1], bbox_max[1]):
            for z in (bbox_min[2], bbox_max[2]):
                p = (x * transform.scale[0], y * transform.scale[1], z * transform.scale[2])
                top = max(top, m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2])
    return top + transform.offset[2]


def height_nm_from_bbox(bbox_min: Vec3, bbox_max: Vec3, transform: ModelTransform = IDENTITY) -> Nm | None:
    """Part height in nm from a model box, or None if the model sits at or below the board surface."""
    top = transformed_top_mm(bbox_min, bbox_max, transform)
    nm = round(top * 1_000_000)
    return nm if nm > 0 else None


def model_variable_names(model_path: str) -> Sequence[str]:
    """Names of ``${VAR}`` variables used in a model path, in order."""
    return re.findall(r"\$\{([^}]+)\}", model_path)
