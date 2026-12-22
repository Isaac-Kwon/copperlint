"""Which boards the router bench runs, and the private working copy each run reads.

Four sets:

- ``synthetic``: generated boards ``<corpus>/synthetic/<name>/`` (never committed), taken at the placement
  in ``<placed>/<name>/plan.kicad_pcb``, with the board's own project file and ``plan.yaml`` intent;
- ``synthetic4``: the 4-layer copies ``<corpus>/synthetic/<name>-4l/`` that ``bench.route.four_layer`` writes
  (generated boards only, never committed), at the placements in ``<placed>/synthetic4/<name>-4l/``;
- ``public``: the committed fixtures and the fetched boards of the manifests that are not holdouts, with
  every track, via and zone fill removed. The placement stays the person's.
- ``public-guard``: the ``public`` boards named in ``PUBLIC_GUARD`` (the 40-board no-regression list), with
  the same stripping. Its results keep their own folder and are not added to the bench history.

Sources are only read. Every run works on a copy under the output folder.
"""

from __future__ import annotations

import shutil
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from copperlint.pipeline import ROOT

FIXTURES = ROOT / "fixtures" / "boards"
COMMITTED = (
    "n0183to2k/n0183to2k.kicad_pcb",
    "i2c-moisture-sensor/i2c-moist-sensor.kicad_pcb",
    "hasp-switchplate/HASwitchPlate.kicad_pcb",
)


@dataclass(frozen=True)
class BenchBoard:
    name: str
    set: str
    """``synthetic``, ``synthetic4`` or ``public``."""
    board: Path
    project: Path | None
    intent: Path | None = None


def _project(board: Path) -> Path | None:
    pro = board.with_suffix(".kicad_pro")
    return pro if pro.is_file() else None


FOUR_LAYER_SUFFIX = "-4l"
"""Folder name suffix of a 4-layer copy of a synthetic board."""


def _synthetic(
    corpus: Path, placed: Path | None, placed_name: str, set_name: str, four: bool
) -> list[BenchBoard]:
    out: list[BenchBoard] = []
    for folder in sorted((corpus / "synthetic").glob("t*")):
        if folder.name.endswith(FOUR_LAYER_SUFFIX) != four:
            continue
        source = folder / f"{folder.name}.kicad_pcb"
        if not source.is_file():
            continue
        board = source
        if placed is not None and (placed / folder.name / f"{placed_name}.kicad_pcb").is_file():
            board = placed / folder.name / f"{placed_name}.kicad_pcb"
        intent = folder / "plan.yaml"
        out.append(
            BenchBoard(folder.name, set_name, board, _project(source), intent if intent.is_file() else None)
        )
    return out


def synthetic(corpus: Path, placed: Path | None, placed_name: str = "plan") -> list[BenchBoard]:
    """Each 2-layer board at its placement ``<placed>/<name>/<placed_name>.kicad_pcb``."""
    return _synthetic(corpus, placed, placed_name, "synthetic", False)


def synthetic4(corpus: Path, placed: Path | None, placed_name: str = "plan") -> list[BenchBoard]:
    """The 4-layer copies, each at ``<placed>/synthetic4/<name>/<placed_name>.kicad_pcb`` when that exists
    (``placed`` is the results folder ``bench.route.four_layer`` wrote to)."""
    return _synthetic(
        corpus, None if placed is None else placed / "synthetic4", placed_name, "synthetic4", True
    )


def public(manifests: Sequence[tuple[Path, Path]]) -> list[BenchBoard]:
    """The committed fixtures, then every fetched non-holdout board of each (manifest, fetch folder)."""
    out: list[BenchBoard] = []
    for rel in COMMITTED:
        board = FIXTURES / rel
        if board.is_file():
            out.append(BenchBoard(board.parent.name, "public", board, _project(board)))
    seen = {b.name for b in out}
    for manifest, fetched in manifests:
        if not manifest.is_file():
            continue
        for row in tomllib.loads(manifest.read_text(encoding="utf-8")).get("board", []):
            name = str(row["name"])
            board = fetched / name / Path(str(row["pcb"])).name
            if row.get("holdout") or name in seen or not board.is_file():
                continue
            seen.add(name)
            out.append(BenchBoard(name, "public", board, _project(board)))
    return out


# Guard set: public boards that routed at 90 % or more on the baseline of 2026-12-22 (commit f54fc17).
# It is the no-regression set for router changes. Source: bench/results/local/route/public.txt of that run.
PUBLIC_GUARD: tuple[str, ...] = (
    "arxwtf-piezopreamp3",
    "battery-can-monitor",
    "bitmorse-speckle-amp-rev2",
    "cn105-heatpump",
    "danchouzhou-nudac",
    "dgaddy-emg-v2",
    "dmxsun-ioboard-4p-isolated",
    "eez-dib-mio-afe3",
    "emeb-sgtl5000-pmod",
    "emeb-tlv320aic3101-pmod",
    "fgallud-adc-ads1262",
    "fgallud-dac-ad5764",
    "foukouda-open-temp",
    "frohro-sdr-trx-v02",
    "funbox-v3",
    "gabeak2-milliohm-meter",
    "giuseppe499-gy-pcm5102a",
    "hasp-switchplate",
    "i2c-moisture-sensor",
    "iorodeo-potentiostat-teensy",
    "leicht-beogram-riaa",
    "leo-silva-eeg",
    "libresolar-mppt-2420-hc",
    "mars0x1-lab",
    "mountaineer",
    "musicbrain-ad5754r",
    "n0183to2k",
    "olimex-bb-ads1220",
    "openeew-sensor",
    "rtes-digitsynth",
    "skiselev-i2s-audio-phat",
    "skunkforce-ads131m02",
    "soldered-ads1115",
    "stustup-bhoa",
    "tanaes-kilnhat",
    "teerat0-usbsoundcard-v2",
    "tianyun-ada4530-tia",
    "tinoest-ltc3780",
    "triglav-uamp",
    "usb-lidar-vl53l9",
)


def public_guard(boards: Sequence[BenchBoard]) -> list[BenchBoard]:
    """The public boards that are in ``PUBLIC_GUARD``, in the order given."""
    return [b for b in boards if b.name in PUBLIC_GUARD]


def working_copy(spec: BenchBoard, folder: Path) -> Path:
    """``<folder>/<name>.kicad_pcb`` (with the project file and ``<name>.intent.yaml``) as a copy of the
    sources, so that an edit of a source during a run does not change what the run reads."""
    folder.mkdir(parents=True, exist_ok=True)
    board = folder / f"{spec.name}.kicad_pcb"
    shutil.copyfile(spec.board, board)
    if spec.project is not None:
        shutil.copyfile(spec.project, board.with_suffix(".kicad_pro"))
    if spec.intent is not None:
        shutil.copyfile(spec.intent, intent_copy(board))
    return board


def intent_copy(board: Path) -> Path:
    return board.with_suffix(".intent.yaml")
