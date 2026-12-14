"""copperlint never touches the schematic: the bridge asks only whether one is open."""

from __future__ import annotations

from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src" / "copperlint"


def test_the_one_schematic_request_is_the_open_documents_read() -> None:
    texts = [p.read_text(encoding="utf-8") for p in sorted(SOURCE.rglob("*.py"))]
    assert not [t for t in texts if "kipy.schematic" in t or "kipy import schematic" in t]
    lines = [ln.strip() for t in texts for ln in t.splitlines() if "DOCTYPE_SCHEMATIC" in ln]
    assert len(lines) == 1 and "get_open_documents(" in lines[0]
