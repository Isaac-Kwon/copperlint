"""Loads the component tables and 3D model data and fills in package class, role and height.

The pure logic lives in ``copperlint.intent.components``; this module does the file access.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from copperlint.core.model import Footprint
from copperlint.intent.components import (
    IDENTITY,
    ModelTransform,
    PackageTable,
    RoleTable,
    classify_footprint,
    classify_footprint_role,
    height_nm_from_bbox,
    package_table_from_data,
    role_table_from_data,
)
from copperlint.io.model3d import BoxCache

DEFAULT_MODEL_ROOT = Path("C:/Program Files/KiCad/10.0/share/kicad/3dmodels")
_MODEL_VAR_RE = re.compile(r"^KICAD\d*_3DMODEL_DIR$|^KISYS3DMOD$|^KICAD\d*_3RD_PARTY$", re.IGNORECASE)
_STEP_SUFFIXES = (".step", ".stp")


def load_tables() -> tuple[PackageTable, RoleTable]:
    text = resources.files("copperlint.intent").joinpath("data/package_classes.yaml").read_text("utf-8")
    data: Mapping[str, Any] = yaml.safe_load(text)
    return package_table_from_data(data), role_table_from_data(data)


@dataclass(frozen=True, slots=True)
class ModelLocations:
    """Where ``${...}`` variables of model paths point. Every KiCad 3D-model variable maps to ``root``."""

    root: Path = DEFAULT_MODEL_ROOT
    project_dir: Path | None = None
    extra: Mapping[str, Path] = field(default_factory=lambda: {})

    @staticmethod
    def from_environment(project_dir: Path | None = None) -> ModelLocations:
        """Root from a KICAD*_3DMODEL_DIR environment variable if one points at a directory."""
        for k, v in sorted(os.environ.items(), reverse=True):
            if re.match(r"^KICAD\d*_3DMODEL_DIR$", k, re.IGNORECASE) and Path(v).is_dir():
                return ModelLocations(Path(v), project_dir)
        return ModelLocations(DEFAULT_MODEL_ROOT, project_dir)


def resolve_model_file(model_path: str, loc: ModelLocations) -> Path | None:
    """Existing file for a board model path, trying ``.step`` / ``.stp`` next to the named file.

    KiCad 10 ships STEP only, while boards still name ``.wrl``; the suffix is swapped. None if not found.
    """

    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in loc.extra:
            return loc.extra[name].as_posix()
        if name.upper() == "KIPRJMOD":
            return loc.project_dir.as_posix() if loc.project_dir else m.group(0)
        if _MODEL_VAR_RE.match(name):
            return loc.root.as_posix()
        env = os.environ.get(name)
        return env if env else m.group(0)

    expanded = re.sub(r"\$\{([^}]+)\}", sub, model_path)
    if "${" in expanded:
        return None
    base = Path(expanded)
    for suffix in (base.suffix, *_STEP_SUFFIXES):
        for cand in (base.with_suffix(suffix), base.with_suffix(suffix.upper())):
            try:
                if cand.is_file():
                    return cand
            except OSError:
                continue
    return None


@dataclass(frozen=True, slots=True)
class ComponentInfo:
    package_class: str
    role: str
    height_nm: int | None


class ComponentKnowledge:
    """Package class, role and height of footprints, with a shared model-box cache."""

    def __init__(
        self,
        locations: ModelLocations | None = None,
        cache: BoxCache | None = None,
        tables: tuple[PackageTable, RoleTable] | None = None,
        read_heights: bool = True,
    ):
        self.read_heights = read_heights
        self.locations = locations or ModelLocations.from_environment()
        self.cache = cache if cache is not None else BoxCache()
        self.packages, self.roles = tables if tables is not None else load_tables()

    def height_nm(self, model_path: str | None, transform: ModelTransform = IDENTITY) -> int | None:
        if not model_path or not self.read_heights:
            return None
        file = resolve_model_file(model_path, self.locations)
        if file is None:
            return None
        try:
            box = self.cache.get_box(file)
        except OSError:
            return None
        return None if box is None else height_nm_from_bbox(box.lo, box.hi, transform)

    def describe(
        self,
        fp: Footprint,
        transform: ModelTransform = IDENTITY,
        *,
        symbol_lib_id: str | None = None,
    ) -> ComponentInfo:
        return ComponentInfo(
            classify_footprint(fp, self.packages),
            classify_footprint_role(fp, self.roles, symbol_lib_id=symbol_lib_id),
            self.height_nm(fp.model_path, transform),
        )

    def annotate(
        self, fps: Iterable[Footprint], transforms: Mapping[str, ModelTransform] | None = None
    ) -> tuple[Footprint, ...]:
        """Footprints with ``package_class`` and ``height`` filled in (``height`` kept if already set)."""
        out: list[Footprint] = []
        for fp in fps:
            info = self.describe(fp, (transforms or {}).get(fp.key, IDENTITY))
            out.append(
                replace(
                    fp,
                    package_class=info.package_class,
                    height=fp.height if fp.height is not None else info.height_nm,
                )
            )
        self.cache.save()
        return tuple(out)


# --------------------------------------------------------------------------- board text scan


@dataclass(frozen=True, slots=True)
class BoardModelEntry:
    lib_id: str
    ref: str
    value: str
    model_path: str | None
    transform: ModelTransform


def _balanced(text: str, start: int) -> int:
    """Index just past the s-expression that opens at ``text[start] == '('``."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _xyz(block: str, name: str) -> tuple[float, float, float] | None:
    m = re.search(rf"\({name}\s+\(xyz\s+([^\s)]+)\s+([^\s)]+)\s+([^\s)]+)\)", block)
    return None if m is None else (float(m.group(1)), float(m.group(2)), float(m.group(3)))


def scan_board_models(pcb_text: str) -> list[BoardModelEntry]:
    """Footprints of a ``.kicad_pcb`` text with their first 3D model and its transform (a light scan,
    not a full parser: enough to feed ``ComponentKnowledge`` and to measure coverage)."""
    out: list[BoardModelEntry] = []
    for m in re.finditer(r'\((?:footprint|module)\s+"([^"]*)"', pcb_text):
        start = m.start()
        block = pcb_text[start : _balanced(pcb_text, start)]
        ref = re.search(r'\((?:property\s+"Reference"|fp_text\s+reference)\s+"([^"]*)"', block)
        val = re.search(r'\((?:property\s+"Value"|fp_text\s+value)\s+"([^"]*)"', block)
        mod = re.search(r'\(model\s+"([^"]*)"', block)
        tf = IDENTITY
        if mod is not None:
            sub = block[mod.start() : _balanced(block, mod.start())]
            old_at = _xyz(sub, "at")  # pre-v5 files give the offset in inches
            tf = ModelTransform(
                _xyz(sub, "offset")
                or (tuple(v * 25.4 for v in old_at) if old_at else None)  # pyright: ignore[reportArgumentType]
                or IDENTITY.offset,
                _xyz(sub, "scale") or IDENTITY.scale,
                _xyz(sub, "rotate") or IDENTITY.rotate,
            )
        out.append(
            BoardModelEntry(
                m.group(1),
                ref.group(1) if ref else "",
                val.group(1) if val else "",
                mod.group(1) if mod else None,
                tf,
            )
        )
    return out
