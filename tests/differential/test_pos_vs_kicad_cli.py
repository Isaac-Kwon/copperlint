"""Footprint poses from the reader must equal ``kicad-cli pcb export pos`` (needs kicad-cli)."""

from __future__ import annotations

import csv
import io
import math
import os
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from copperlint.core.model import Side
from copperlint.io.kicad_file.reader import OutlineOpen, load_board

pytestmark = pytest.mark.kicad

REPO_ROOT = Path(__file__).resolve().parents[2]
BOARDS = sorted((REPO_ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb")) + sorted(
    (REPO_ROOT / "fixtures" / "fetched").glob("*/*.kicad_pcb")
)
_DEFAULT_WINDOWS_CLI = Path("C:/Program Files/KiCad/10.0/bin/kicad-cli.exe")


def _kicad_cli() -> str | None:
    env = os.environ.get("KICAD_CLI")
    if env:
        return env
    found = shutil.which("kicad-cli")
    if found:
        return found
    return str(_DEFAULT_WINDOWS_CLI) if _DEFAULT_WINDOWS_CLI.exists() else None


def _export_pos(cli: str, board: Path, out: Path) -> list[dict[str, str]]:
    # kicad-cli never writes next to the board here: the output goes to ``out`` only.
    proc = subprocess.run(
        [
            cli,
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
            str(out),
            str(board),
        ],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return list(csv.DictReader(io.StringIO(out.read_text(encoding="utf-8"))))


def _milli(text: str, scale: int) -> int:
    """Decimal text with at most 6 decimals to an int in 1/``scale`` units, exactly."""
    from decimal import ROUND_HALF_EVEN, Decimal

    return int((Decimal(text) * scale).to_integral_value(rounding=ROUND_HALF_EVEN))


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_positions_match_kicad_cli(board: Path, tmp_path: Path) -> None:
    cli = _kicad_cli()
    if cli is None:
        pytest.skip("kicad-cli not found")
    try:
        result = load_board(board)
    except OutlineOpen:
        pytest.xfail("board outline is not closed; the reader refuses it by design")
    rows = _export_pos(cli, board, tmp_path / "pos.csv")

    st, pl = result.static, result.placement
    ox, oy = st.origin
    ours: Counter[tuple[str, int, int, int, str]] = Counter()
    for i, fp in enumerate(st.footprints):
        if "exclude_from_pos_files" in fp.attributes:
            continue
        side = "bottom" if int(pl.side[i]) == int(Side.BOTTOM) else "top"
        # the export negates Y; its angle is the file angle modulo 360 on both sides
        ours[(fp.ref, int(pl.x[i]) + ox, -(int(pl.y[i]) + oy), int(pl.rot[i]), side)] += 1

    theirs: Counter[tuple[str, int, int, int, str]] = Counter()
    for r in rows:
        theirs[
            (
                r["Ref"],
                _milli(r["PosX"], 10**6),
                _milli(r["PosY"], 10**6),
                _milli(r["Rot"], 1000) % 360000,
                r["Side"],
            )
        ] += 1

    assert sum(theirs.values()) == len(rows)
    assert ours == theirs


_IPC_PAD = re.compile(r"^3[12]7.{14}\s+(\S+)\s+-(\S*)\s+.*?X([+-]\d+)Y([+-]\d+)X\d+Y\d+R(\d+)")
_IPC_UNIT_NM = 2540  # IPC-D-356 as written by KiCad: 0.0001 inch


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_pad_centres_and_angles_match_ipc_d356(board: Path, tmp_path: Path) -> None:
    """Pad centres and absolute pad angles rebuilt from the footprint frame equal KiCad's own."""
    cli = _kicad_cli()
    if cli is None:
        pytest.skip("kicad-cli not found")
    try:
        result = load_board(board)
    except OutlineOpen:
        pytest.xfail("board outline is not closed; the reader refuses it by design")
    out = tmp_path / "t.ipc"
    proc = subprocess.run(
        [cli, "pcb", "export", "ipcd356", "-o", str(out), str(board)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    st, pl = result.static, result.placement
    ox, oy = st.origin
    ours: dict[tuple[str, str], list[tuple[float, float, int]]] = {}
    for i, fp in enumerate(st.footprints):
        bottom = int(pl.side[i]) == int(Side.BOTTOM)
        rot_deg = int(pl.rot[i]) / 1000.0
        a = math.radians(rot_deg)
        c, s = math.cos(a), math.sin(a)
        for pad in fp.pads:
            u, v = pad.at[0], (-pad.at[1] if bottom else pad.at[1])
            x = int(pl.x[i]) + ox + u * c + v * s
            y = int(pl.y[i]) + oy - u * s + v * c
            ang = (int(pl.rot[i]) + (-pad.angle if bottom else pad.angle)) % 360000
            ours.setdefault((fp.ref, pad.number), []).append((x, -y, ang))

    entries = []
    for line in out.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _IPC_PAD.match(line)
        if m is not None and m.group(1) != "VIA":
            entries.append(
                (
                    m.group(1),
                    m.group(2),
                    int(m.group(3)) * _IPC_UNIT_NM,
                    int(m.group(4)) * _IPC_UNIT_NM,
                    int(m.group(5)),
                )
            )
    # the IPC file is shifted by a board-specific origin; take the shift from one unambiguous pad
    dx = dy = 0
    for ref, pin, x, y, _r in entries:
        if len(ours.get((ref, pin), [])) == 1:
            cx, cy, _ = ours[(ref, pin)][0]
            dx, dy = x - cx, y - cy
            break

    checked = 0
    for ref, pin, x, y, r in entries:
        x -= dx
        y -= dy
        cands = ours.get((ref, pin), [])
        assert cands, f"{ref} pad {pin} in the IPC file but not in the reader"
        ok = [(cx, cy, ca) for cx, cy, ca in cands if abs(cx - x) <= 4000 and abs(cy - y) <= 4000]
        assert ok, f"{ref} pad {pin}: IPC ({x}, {y}) vs reader {cands}"
        # KiCad prints the pad angle in the Y-negated frame, as whole degrees in [0, 360)
        assert any(abs((-ca / 1000.0 - r + 180) % 360 - 180) <= 1.0 for _, _, ca in ok), (
            f"{ref} pad {pin}: IPC angle {r} vs reader {[ca for _, _, ca in ok]}"
        )
        checked += 1
    assert checked > 0
