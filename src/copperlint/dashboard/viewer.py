"""The report viewer: static files plus a thin wrapper that opens a report through the daemon.

The viewer no longer has its own server. ``view`` checks the report, makes sure the daemon runs,
opens the report as a read-only session and opens a one-time launch URL (code -> cookie), so no
long-lived secret appears in a URL.
"""

from __future__ import annotations

import json
from pathlib import Path

STATIC_DIR = Path(__file__).parent / "static"


def load_report(path: Path) -> bytes:
    data = path.read_bytes()
    doc = json.loads(data)
    if not isinstance(doc, dict) or not str(doc.get("schema", "")).startswith("copperlint/report@"):  # type: ignore[reportUnknownMemberType]
        raise ValueError(f"{path} is not a copperlint report (schema copperlint/report@N expected)")
    return data


def view(report: Path, open_browser: bool = True) -> int:
    try:
        load_report(report)
    except (OSError, ValueError) as err:
        print(f"copperlint view: {err}")
        return 2
    from copperlint.daemon.cli import open_ui

    return open_ui(report, open_browser=open_browser, print_only=not open_browser)
