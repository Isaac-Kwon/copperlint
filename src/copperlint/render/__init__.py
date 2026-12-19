"""Board snapshot renderer: deterministic SVG of a board with lint violations marked.

The renderer reads the model and a report and returns SVG text; only ``render.cli`` and ``render.png``
write files. It is deliberately outside the pure packages (``core``, ``rules``, ``intent``, ``solver``).
"""

from copperlint.render.report import Mark, load_marks, marks_from_report
from copperlint.render.svg import GhostRoute, HeatGrid, RenderOptions, VariantMarks, focus_crop, render_svg

__all__ = [
    "GhostRoute",
    "HeatGrid",
    "Mark",
    "RenderOptions",
    "VariantMarks",
    "focus_crop",
    "load_marks",
    "marks_from_report",
    "render_svg",
]
