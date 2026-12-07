"""A tiny regex scan of a .kicad_pcb file for tests (the real reader lives elsewhere).

Gives the footprint list and the pad-uuid to reference map that the DRC importer takes as arguments.
"""

import re
from pathlib import Path

from copperlint.io.kicad_file.drc_import import FootprintRef

_FP_SPLIT = re.compile(r"\n\t\(footprint ")
_REF = re.compile(r'\(property "Reference" "([^"]*)"')
_AT = re.compile(r"\n\t\t\(at ([-0-9.]+) ([-0-9.]+)")
_FP_UUID = re.compile(r'\n\t\t\(uuid "([^"]+)"\)')
_PAD_BLOCK = re.compile(r"\n\t\t\(pad .*?\n\t\t\)", re.S)
_PAD_UUID = re.compile(r'\(uuid "([^"]+)"\)')


def scan_board(path: Path) -> tuple[list[FootprintRef], dict[str, str]]:
    text = path.read_text(encoding="utf-8")
    chunks = _FP_SPLIT.split(text)[1:]
    fps: list[FootprintRef] = []
    pads: dict[str, str] = {}
    for chunk in chunks:
        m_ref, m_at, m_uuid = _REF.search(chunk), _AT.search(chunk), _FP_UUID.search(chunk)
        if not (m_ref and m_at and m_uuid):
            continue
        ref = m_ref[1]
        fps.append(
            FootprintRef(
                ref=ref,
                component_id=f"fp:{m_uuid[1]}",
                x_mm=float(m_at[1]),
                y_mm=float(m_at[2]),
                uuid=m_uuid[1],
            )
        )
        for pad in _PAD_BLOCK.finditer(chunk):
            pu = _PAD_UUID.search(pad[0])
            if pu:
                pads[pu[1]] = ref
    return fps, pads
