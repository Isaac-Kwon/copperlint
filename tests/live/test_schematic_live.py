"""The board side of the schematic link in the KiCad box. The box runs pcbnew on its own, where KiCad does
not cross-probe, so a pick travelling between the editors is not covered here."""

from __future__ import annotations

import pytest
from test_board_live import box, run  # noqa: F401 - the fixture and the runner

pytestmark = pytest.mark.live


def test_a_standalone_board_editor_reports_no_schematic_and_takes_a_select(box) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    out = run(
        box,
        """
s = open_session()
try:
    ref = free_ref(s)
    s.select([], [ref], None, False)
    got = s.kicad_selection()
    out["open"] = got["schematic_open"]
    out["selected"] = [c["ref"] for c in s.components() if c["id"] in got["ids"]] == [ref]
finally:
    s.close()
""",
    )
    assert out["open"] is not True
    assert out["selected"]
