"""Thin wrapper around ``kicad-cli``.

Every command runs on a private temporary copy of the board, never on the user's file. The copy sits in a
fresh directory together with a project file written by copperlint, so the result does not depend on the
user's project state (which checks are silenced, severities, rules). Commands have timeouts.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from copperlint.intent.dru import CANARY_NAME, with_canary

ENV_VAR = "COPPERLINT_KICAD_CLI"

DEFAULT_TIMEOUT_S = 120.0
# DRC has a fixed floor of a few seconds, then grows with board size (about 47 s for an 88 MB board).
DRC_BASE_TIMEOUT_S = 60.0
DRC_PER_MB_TIMEOUT_S = 3.0

# Every check key a project can carry (KiCad 10.0.4). Pinned so the output does not depend on the user's
# project; the importer decides what is shown.
DRC_CHECK_KEYS: tuple[str, ...] = (
    "annular_width", "clearance", "connection_width", "copper_edge_clearance", "copper_sliver",
    "courtyards_overlap", "creepage", "diff_pair_gap_out_of_range",
    "diff_pair_uncoupled_length_too_long", "drill_out_of_range", "duplicate_footprints",
    "extra_footprint", "footprint", "footprint_filters_mismatch", "footprint_symbol_mismatch",
    "footprint_type_mismatch", "hole_clearance", "hole_near_hole", "hole_to_hole", "holes_co_located",
    "invalid_outline", "isolated_copper", "item_on_disabled_layer", "items_not_allowed",
    "length_out_of_range", "lib_footprint_issues", "lib_footprint_mismatch", "malformed_courtyard",
    "microvia_drill_out_of_range", "mirrored_text_on_front_layer", "missing_courtyard",
    "missing_footprint", "net_conflict", "nonmirrored_text_on_back_layer", "npth_inside_courtyard",
    "padstack", "pth_inside_courtyard", "shorting_items", "silk_edge_clearance", "silk_over_copper",
    "silk_overlap", "skew_out_of_range", "solder_mask_bridge", "starved_thermal", "text_height",
    "text_thickness", "through_hole_pad_without_hole", "too_many_vias", "track_angle", "track_dangling",
    "track_not_centered_on_via", "track_segment_length", "track_width", "tracks_crossing",
    "tuning_profile_track_geometries", "unconnected_items", "unresolved_variable", "via_dangling",
    "zones_intersect",
)  # fmt: skip

_DEFAULT_PATHS_WINDOWS = (
    "C:/Program Files/KiCad/{v}/bin/kicad-cli.exe",
    "C:/Program Files (x86)/KiCad/{v}/bin/kicad-cli.exe",
)
_DEFAULT_PATHS_MAC = ("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",)
_DEFAULT_PATHS_POSIX = ("/usr/bin/kicad-cli", "/usr/local/bin/kicad-cli", "/opt/kicad/bin/kicad-cli")
_KNOWN_MAJORS = ("11.0", "10.0", "9.0")


class KicadCliError(RuntimeError):
    """kicad-cli missing, failed, timed out or produced unusable output."""


@dataclass(frozen=True)
class CliResult:
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class DrcRun:
    """Parsed DRC JSON plus the process facts."""

    report: dict[str, Any]
    returncode: int
    stdout: str


@dataclass(frozen=True)
class PosRow:
    ref: str
    value: str
    package: str
    x_mm: float
    y_mm: float  # as printed by kicad-cli, i.e. negated against the board file
    rot_deg: float
    side: str


def _candidate_paths() -> list[str]:
    out: list[str] = []
    if os.name == "nt":
        out.extend(p.format(v=v) for v in _KNOWN_MAJORS for p in _DEFAULT_PATHS_WINDOWS)
    elif os.uname().sysname == "Darwin":
        out.extend(_DEFAULT_PATHS_MAC)
    else:
        out.extend(_DEFAULT_PATHS_POSIX)
    return out


def locate_kicad_cli(env: dict[str, str] | None = None) -> Path | None:
    """Find kicad-cli: ``COPPERLINT_KICAD_CLI``, then PATH, then default install locations."""
    environ = os.environ if env is None else env
    configured = environ.get(ENV_VAR)
    if configured:
        p = Path(configured)
        return p if p.is_file() else None
    found = shutil.which("kicad-cli", path=environ.get("PATH"))
    if found:
        return Path(found)
    for cand in _candidate_paths():
        if Path(cand).is_file():
            return Path(cand)
    return None


def minimal_project_json(base: dict[str, Any] | None = None) -> str:
    """A project file copperlint controls: every check is pinned to ``error``. ``base`` is a parsed project
    whose other settings (net classes, design rules) are kept."""
    doc: dict[str, Any] = dict(base) if base else {"meta": {"filename": "board.kicad_pro", "version": 3}}
    board: dict[str, Any] = dict(doc.get("board") or {})
    ds: dict[str, Any] = dict(board.get("design_settings") or {})
    ds["rule_severities"] = {k: "error" for k in DRC_CHECK_KEYS}
    ds.pop("drc_exclusions", None)
    board["design_settings"] = ds
    doc["board"] = board
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


class KicadCli:
    def __init__(self, exe: Path | str | None = None, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        resolved = Path(exe) if exe is not None else locate_kicad_cli()
        if resolved is None or not resolved.is_file():
            raise KicadCliError(f"kicad-cli not found (set {ENV_VAR} or put it on PATH)")
        self.exe = resolved
        self.timeout_s = timeout_s

    # -- process -------------------------------------------------------------------------------------
    def _run(self, args: Sequence[str | Path], *, timeout_s: float | None = None) -> CliResult:
        cmd = [str(self.exe), *map(str, args)]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s if timeout_s is None else timeout_s,
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise KicadCliError(f"kicad-cli timed out: {' '.join(cmd[1:4])}") from exc
        except OSError as exc:
            raise KicadCliError(f"cannot run kicad-cli: {exc}") from exc
        return CliResult(proc.returncode, proc.stdout, proc.stderr)

    @staticmethod
    def _stage(board: Path, workdir: Path, *, with_project: bool, project_json: str | None = None) -> Path:
        """Copy the board (and optionally a copperlint-written project) into ``workdir``."""
        if not board.is_file():
            raise KicadCliError(f"board file not found: {board}")
        copy = workdir / "board.kicad_pcb"
        shutil.copyfile(board, copy)
        if with_project:
            text = project_json if project_json is not None else minimal_project_json()
            (workdir / "board.kicad_pro").write_text(text, encoding="utf-8")
        return copy

    # -- commands ------------------------------------------------------------------------------------
    def version(self) -> str:
        res = self._run(["version"], timeout_s=30)
        if res.returncode != 0:
            raise KicadCliError(f"kicad-cli version failed: {res.returncode}")
        return res.stdout.strip()

    def run_drc(
        self,
        board: Path,
        *,
        extra_rules: str | None = None,
        timeout_s: float | None = None,
        project_json: str | None = None,
    ) -> DrcRun:
        """DRC on a temporary copy with a copperlint project (``project_json`` replaces the minimal one, e.g.
        to carry the net classes the check should use). ``extra_rules`` is written as ``.kicad_dru``."""
        size_mb = board.stat().st_size / 1e6 if board.is_file() else 0.0
        limit = timeout_s if timeout_s is not None else DRC_BASE_TIMEOUT_S + DRC_PER_MB_TIMEOUT_S * size_mb
        with tempfile.TemporaryDirectory(prefix="copperlint-drc-") as tmp:
            work = Path(tmp)
            copy = self._stage(board, work, with_project=True, project_json=project_json)
            if extra_rules:
                (work / "board.kicad_dru").write_text(extra_rules, encoding="utf-8")
            out = work / "drc.json"
            res = self._run(
                ["pcb", "drc", "--format", "json", "--severity-all", "--units", "mm", "-o", out, copy],
                timeout_s=limit,
            )
            if res.returncode == 3 or not out.is_file():
                raise KicadCliError(
                    f"kicad-cli could not run DRC (exit {res.returncode}): {res.stdout[-300:]}"
                )
            try:
                report = json.loads(out.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise KicadCliError(f"DRC output is not JSON: {exc}") from exc
        if not isinstance(report, dict):
            raise KicadCliError("DRC output has an unexpected shape")
        return DrcRun(report=report, returncode=res.returncode, stdout=res.stdout)

    def refill(self, text: str, *, project_json: str | None = None, timeout_s: float | None = None) -> str:
        """``text`` with every zone refilled: ``pcb drc --refill-zones --save-board`` on a temporary copy with
        a copperlint project (``project_json``: e.g. to carry the net classes). Returns the saved board text
        with the input's line endings. The caller's files are never touched."""
        return self.refill_drc(text, project_json=project_json, timeout_s=timeout_s)[0]

    def refill_drc(
        self,
        text: str,
        *,
        project_json: str | None = None,
        timeout_s: float | None = None,
        extra_rules: str | None = None,
    ) -> tuple[str, DrcRun]:
        """``refill`` plus the DRC report of the refilled board (every check, as ``run_drc``).

        ``extra_rules`` (``.kicad_dru`` text) applies to the refill. A canary rule is appended to it and its
        findings are removed from the report; a missing canary means KiCad dropped the whole file, which is
        an error."""
        size_mb = len(text) / 1e6
        limit = timeout_s if timeout_s is not None else DRC_BASE_TIMEOUT_S + DRC_PER_MB_TIMEOUT_S * size_mb
        with tempfile.TemporaryDirectory(prefix="copperlint-refill-") as tmp:
            work = Path(tmp)
            copy = work / "board.kicad_pcb"
            copy.write_bytes(text.encode("utf-8"))
            pj = project_json if project_json is not None else minimal_project_json()
            (work / "board.kicad_pro").write_text(pj, encoding="utf-8")
            if extra_rules is not None:
                (work / "board.kicad_dru").write_text(with_canary(extra_rules), encoding="utf-8")
            out = work / "drc.json"
            res = self._run(
                [
                    "pcb",
                    "drc",
                    "--refill-zones",
                    "--save-board",
                    "--format",
                    "json",
                    "--severity-all",
                    "--units",
                    "mm",
                    "-o",
                    out,
                    copy,
                ],
                timeout_s=limit,
            )
            if res.returncode == 3 or not out.is_file():
                raise KicadCliError(
                    f"kicad-cli could not refill the zones (exit {res.returncode}): {res.stdout[-300:]}"
                )
            saved = copy.read_bytes().decode("utf-8")
            try:
                report = json.loads(out.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise KicadCliError(f"DRC output is not JSON: {exc}") from exc
        if not isinstance(report, dict):
            raise KicadCliError("DRC output has an unexpected shape")
        if extra_rules is not None:
            found = report.get("violations") or []
            kept = [v for v in found if CANARY_NAME not in str(v.get("description", ""))]
            if len(kept) == len(found) and "(footprint " in text:
                raise KicadCliError("kicad-cli did not read the design rules (the canary rule did not fire)")
            report["violations"] = kept
        # kicad-cli writes the platform's line ending; keep the input's so the copy does not depend on the OS
        saved = saved.replace("\r\n", "\n")
        if "\r\n" in text:
            saved = saved.replace("\n", "\r\n")
        return saved, DrcRun(report=report, returncode=res.returncode, stdout=res.stdout)

    def export_pos(self, board: Path) -> list[PosRow]:
        """Footprint positions as kicad-cli prints them (mm, Y negated). Cross-check only."""
        with tempfile.TemporaryDirectory(prefix="copperlint-pos-") as tmp:
            work = Path(tmp)
            copy = self._stage(board, work, with_project=False)
            out = work / "pos.csv"
            res = self._run(
                [
                    "pcb",
                    "export",
                    "pos",
                    "--units",
                    "mm",
                    "--format",
                    "csv",
                    "--side",
                    "both",
                    "-o",
                    out,
                    copy,
                ]
            )
            if res.returncode != 0 or not out.is_file():
                raise KicadCliError(f"pos export failed (exit {res.returncode})")
            text = out.read_text(encoding="utf-8")
        return parse_pos_csv(text)

    def upgrade_copy(self, board: Path, dest_dir: Path) -> Path:
        """Upgrade a copy of the board to the installed file version; the original is not touched."""
        copy = self._stage(board, dest_dir, with_project=False)
        res = self._run(["pcb", "upgrade", "--force", copy])
        if res.returncode != 0:
            raise KicadCliError(f"pcb upgrade failed (exit {res.returncode})")
        return copy

    def export_svg(
        self,
        board: Path,
        out: Path,
        layers: Iterable[str] = ("F.Cu", "Edge.Cuts"),
        extra_args: Sequence[str] = (),
    ) -> Path:
        """Single-file SVG of the given layers, written to ``out``. ``extra_args`` go before the input."""
        with tempfile.TemporaryDirectory(prefix="copperlint-svg-") as tmp:
            work = Path(tmp)
            copy = self._stage(board, work, with_project=False)
            tmp_out = work / "out.svg"
            res = self._run(
                [
                    "pcb",
                    "export",
                    "svg",
                    "--mode-single",
                    "-l",
                    ",".join(layers),
                    *extra_args,
                    "-o",
                    tmp_out,
                    copy,
                ]
            )
            if res.returncode != 0 or not tmp_out.is_file():
                raise KicadCliError(f"svg export failed (exit {res.returncode})")
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tmp_out, out)
        return out


def parse_pos_csv(text: str) -> list[PosRow]:
    rows: list[PosRow] = []
    for rec in csv.DictReader(io.StringIO(text)):
        try:
            rows.append(
                PosRow(
                    ref=rec["Ref"],
                    value=rec["Val"],
                    package=rec["Package"],
                    x_mm=float(rec["PosX"]),
                    y_mm=float(rec["PosY"]),
                    rot_deg=float(rec["Rot"]),
                    side=rec["Side"],
                )
            )
        except (KeyError, ValueError) as exc:
            raise KicadCliError(f"unexpected pos csv row: {rec}") from exc
    return rows


_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")


def parse_version(text: str) -> tuple[int, int, int] | None:
    m = _VERSION_RE.match(text.strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None
