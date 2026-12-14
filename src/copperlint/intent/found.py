"""The per-board switch "ignore the current placement" (``project.found_placement`` of the intent file).

``keep`` (the default, and what a missing field means): the positions found on the board carry intent, as a
person's hand placement does. ``ignore``: they carry none; the placer starts from scratch, the assembly stages
every part that is not locked or held anew, and a planner never reads a position as evidence. The switch is a
person's choice: it lives in ``project``, a section no agent can write, and the window is the only tool that
sets it. Locked parts and kept holds never move either way. Pure: reads a parsed intent document.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

KEY: Final = "found_placement"
VALUES: Final = ("keep", "ignore")
IGNORE_NOTE: Final = (
    "The person switched on found_placement: ignore for this board: the current positions carry no intent. "
    "Plan from the datasheets and the netlist only; locked parts stay anchors."
)


def found_placement(doc: Mapping[str, Any] | None) -> str:
    """``"ignore"`` when the intent's ``project.found_placement`` says so, else ``"keep"``."""
    if not isinstance(doc, Mapping):
        return "keep"
    project: Any = doc.get("project")
    if isinstance(project, Mapping) and project.get(KEY) == "ignore":  # pyright: ignore[reportUnknownMemberType]
        return "ignore"
    return "keep"
