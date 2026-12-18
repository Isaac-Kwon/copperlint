"""The Hand tab in a headless browser on a scratch daemon (``scripts/hand_browser.py``).

Marked ``live`` so the default gate leaves it out: it needs Edge or Chrome on this machine. Run it with
``uv run pytest -m live tests/ui_browser -q -s``.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.live

ROOT = Path(__file__).resolve().parents[2]


def test_hand_tab_browser_run(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("hand_browser", ROOT / "scripts" / "hand_browser.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hand_browser"] = mod
    spec.loader.exec_module(mod)
    if not any(shutil.which(b) or Path(b).exists() for b in mod.shots.BROWSERS):
        pytest.skip("no Edge or Chrome found")
    assert mod.main([str(tmp_path)]) == 0
