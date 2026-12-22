"""Turns a 2-layer board into a 4-layer one (F.Cu, In1.Cu, In2.Cu, B.Cu) for the router bench.

``to_four_layer`` is text in, text out: it adds the two inner copper layers to ``(layers ...)`` and, when
the file has a ``(stackup)``, the matching copper and dielectric rows. Nothing else changes, so every pad,
track and zone stays where it was.

The command line writes only git-ignored folders: ``<corpus>/synthetic/<name>-4l/`` for the generated
boards ``t3-mcu-usb`` and ``t4-daq-mixed`` (named ``t3-4l`` and ``t4-4l``) and
``bench/results/local/synthetic4/<name>-4l/plan.kicad_pcb`` for their r2 placements. Sources are only read.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

INNER = ("In1.Cu", "In2.Cu")
_INNER_IDS = {"In1.Cu": 4, "In2.Cu": 6}
SOURCES = {"t3-4l": "t3-mcu-usb", "t4-4l": "t4-daq-mixed"}
_FRONT = re.compile(r'^([ \t]*)\(0 "F\.Cu" [^)]*\)[ \t]*\n', re.M)
_BACK_ROW = re.compile(r'^([ \t]*)\(layer "B\.Cu"', re.M)


class FourLayerError(ValueError):
    """The text is not a 2-layer KiCad board this conversion understands."""


def _matching(text: str, start: int) -> int:
    """Index just after the paren group that opens at ``start`` (quoted strings are skipped)."""
    depth = 0
    i = start
    while i < len(text):
        c = text[i]
        if c == '"':
            i += 1
            while text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise FourLayerError("unbalanced parentheses")


def _stackup_rows(indent: str, core_mm: float) -> str:
    rows: list[str] = []
    for n, name in enumerate(INNER, start=1):
        rows.append(f'{indent}(layer "dielectric {n + 1}" (type "core") (thickness {core_mm}) ')
        rows[-1] += '(material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))\n'
        rows.append(f'{indent}(layer "{name}" (type "copper") (thickness 0.035))\n')
    return "".join(rows)


def to_four_layer(text: str, *, core_mm: float = 0.2) -> str:
    """The board with In1.Cu and In2.Cu (signal) added; a board that already has them is returned as is."""
    if '"In1.Cu"' in text:
        return text
    front = _FRONT.search(text)
    if front is None or '(2 "B.Cu"' not in text:
        raise FourLayerError("no F.Cu / B.Cu entries in (layers ...)")
    indent = front.group(1)
    rows = "".join(f'{indent}({_INNER_IDS[n]} "{n}" signal)\n' for n in INNER)
    out = text[: front.end()] + rows + text[front.end() :]
    start = out.find("(stackup")
    if start >= 0:
        end = _matching(out, start)
        block = out[start:end]
        back = _BACK_ROW.search(block)
        if back is None:
            raise FourLayerError("(stackup) has no B.Cu row")
        # The existing dielectric between F.Cu and B.Cu stays; the inner pair is added below it.
        block = block[: back.start()] + _stackup_rows(back.group(1), core_mm) + block[back.start() :]
        out = out[:start] + block + out[end:]
    return out


def _write(board: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(to_four_layer(board.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    return dest


def build_synthetic(corpus: Path, results: Path) -> list[Path]:
    """Write t3-4l and t4-4l (board, project, plan) and the 4-layer r2 placements; returns the boards."""
    made: list[Path] = []
    for new, old in SOURCES.items():
        src = corpus / "synthetic" / old
        if not (src / f"{old}.kicad_pcb").is_file():
            continue
        dst = corpus / "synthetic" / new
        made.append(_write(src / f"{old}.kicad_pcb", dst / f"{new}.kicad_pcb"))
        for suffix, name in ((".kicad_pro", f"{new}.kicad_pro"), (".yaml", "plan.yaml")):
            source = src / (f"{old}{suffix}" if suffix == ".kicad_pro" else "plan.yaml")
            if source.is_file():
                shutil.copyfile(source, dst / name)
        for placed in sorted((results / "br1" / "r2" / old).glob("*.kicad_pcb")):
            if ".routed." in placed.name:
                continue
            made.append(_write(placed, results / "synthetic4" / new / placed.name))
    return made


def sanity(board: Path) -> str:
    """Upgrade a copy with kicad-cli and run DRC once; returns a one-line summary."""
    import tempfile

    from copperlint.io.kicad_file.kicad_cli import KicadCli, KicadCliError, locate_kicad_cli

    if locate_kicad_cli() is None:
        return "kicad-cli not found: skipped"
    cli = KicadCli()
    with tempfile.TemporaryDirectory(prefix="copperlint-4l-") as tmp:
        try:
            copy = cli.upgrade_copy(board, Path(tmp))
            run = cli.run_drc(copy, timeout_s=600)
        except KicadCliError as exc:
            return f"kicad-cli check failed: {exc}"
    violations = run.report.get("violations", [])
    return f"upgrade ok, DRC ran: {len(violations)} violations"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--corpus", type=Path, default=Path("private/corpus"))
    ap.add_argument("--results", type=Path, default=Path("bench/results/local"))
    ap.add_argument("--no-check", action="store_true", help="skip the kicad-cli upgrade and DRC")
    ns = ap.parse_args(argv)
    boards = build_synthetic(ns.corpus, ns.results)
    if not boards:
        print("no source boards found", file=sys.stderr)
        return 1
    for board in boards:
        print(board)
    if not ns.no_check:
        print(sanity(boards[0]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
