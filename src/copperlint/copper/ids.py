"""Ids of copper items that copperlint writes, so a later run or a rule can recognise its own items. Pure."""

from __future__ import annotations

import uuid
from typing import Final

STITCH_KEY: Final = "copperlint:stitch"
_STITCH_NS: Final = uuid.UUID("3c6e2a9d-1f4b-4b8e-a0d7-9e5c7f1b2a64")


def stitch_uuid(net: str, x: int, y: int) -> str:
    """Id of a stitching via of ``net`` at board coordinates ``(x, y)`` nm."""
    return str(uuid.uuid5(_STITCH_NS, f"{STITCH_KEY}|{net}|{x}|{y}"))
