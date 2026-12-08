"""Shared pieces of the mixed-signal rule tests: board edits and intent entries."""

from __future__ import annotations

import dataclasses
from typing import Any

import numpy as np
from routed_path_support import BoardSpec, BoardTuple, PadSpec, PartSpec, facts_of, nm, run, trk, via

from copperlint.core.model import Polygon

__all__ = [
    "BoardSpec",
    "PadSpec",
    "PartSpec",
    "entry",
    "facts_of",
    "finish",
    "nm",
    "run",
    "trk",
    "via",
]


def entry(**kw: Any) -> dict[str, Any]:
    return {"provenance": {"by": "human"}, "status": "approved", **kw}


def finish(
    spec: BoardSpec,
    courtyards: dict[str, float] | None = None,
    functions: dict[str, str] | None = None,
    values: dict[str, str] | None = None,
) -> BoardTuple:
    """Build; give parts a square courtyard (``ref -> half size in mm``), pins a function and a value."""
    static, pl, routing = spec.build()
    fps = []
    for fp in static.footprints:
        pads = tuple(
            dataclasses.replace(p, pinfunction=(functions or {}).get(f"{fp.ref}.{p.number}", p.pinfunction))
            for p in fp.pads
        )
        half = (courtyards or {}).get(fp.ref)
        court = fp.courtyard_mount
        if half is not None:
            h = nm(half)
            court = (Polygon(np.array([[-h, -h], [h, -h], [h, h], [-h, h]], dtype=np.int64)),)
        value = (values or {}).get(fp.ref)
        fields = (("Value", value),) if value is not None else fp.fields
        fps.append(dataclasses.replace(fp, pads=pads, courtyard_mount=court, fields=fields))
    return dataclasses.replace(static, footprints=tuple(fps)), pl, routing
