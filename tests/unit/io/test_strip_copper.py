"""strip_copper: removes copper of named nets only, keeps every other byte."""

from __future__ import annotations

from copperlint.io.kicad_file.writer import strip_copper

TEXT = """(kicad_pcb
\t(version 20240108)
\t(net 0 "")
\t(net 1 "A")
\t(net 2 "B")
\t(segment
\t\t(start 0 0)
\t\t(end 1 0)
\t\t(width 0.2)
\t\t(layer "F.Cu")
\t\t(net 1)
\t)
\t(via
\t\t(at 1 0)
\t\t(size 0.6)
\t\t(drill 0.3)
\t\t(layers "F.Cu" "B.Cu")
\t\t(net "A")
\t)
\t(segment
\t\t(start 0 5)
\t\t(end 1 5)
\t\t(width 0.2)
\t\t(layer "F.Cu")
\t\t(net 2)
\t)
\t(zone
\t\t(net 1)
\t\t(layer "F.Cu")
\t\t(polygon
\t\t\t(pts (xy 0 0) (xy 1 0) (xy 1 1))
\t\t)
\t\t(filled_polygon
\t\t\t(layer "F.Cu")
\t\t\t(pts (xy 0 0) (xy 1 0) (xy 1 1))
\t\t)
\t)
)
"""


def test_nothing_to_strip_is_identity() -> None:
    assert strip_copper(TEXT, []) == (TEXT, {})
    assert strip_copper(TEXT, ["Z"]) == (TEXT, {})


def test_strips_only_the_named_net_and_keeps_outlines() -> None:
    out, counts = strip_copper(TEXT, ["A"])
    assert counts == {"A": {"tracks": 1, "vias": 1, "zone_fills": 1}}
    assert "(start 0 5)" in out and "(polygon" in out
    assert "(via" not in out and "filled_polygon" not in out and "(start 0 0)" not in out
    assert out.count(chr(10)) == TEXT.count(chr(10)) - 7 - 7 - 4  # segment, via, filled_polygon lines
