"""Fallback sweep of the converter-input generators."""

from __future__ import annotations

from types import SimpleNamespace

from copperlint.tools import defects as D
from copperlint.tools.defects_ms_next import _sweep


def test_fallback_sweep_marks_its_control_magnitude() -> None:
    ctx = SimpleNamespace(limits=D.Limits({}))
    sweep = _sweep(ctx, "X-RULE", "max_mm", 3.0)  # type: ignore[arg-type]
    controls = [m for m, _, _ in sweep if m.endswith(D.CONTROL_SUFFIX.strip())]
    assert len(controls) == 1 and controls[0].startswith("0.9x")
    assert [m for m, _, _ in sweep if "control" in m] == controls
