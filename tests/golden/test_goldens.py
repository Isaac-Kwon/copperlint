"""Golden slices: per (board, rule) part of the report body, compared byte for byte.

Regenerate with ``scripts/regen_goldens.py`` only on purpose; the diff needs a reason per rule.
"""

from __future__ import annotations

from typing import Any

import pytest
from golden_slices import GOLDEN_DIR, all_slices, committed_boards, lint_body_of

BOARDS = committed_boards()


@pytest.fixture(scope="module")
def slices() -> dict[str, dict[str, bytes]]:
    return {}


def _slices_for(cache: dict[str, dict[str, bytes]], name: str) -> dict[str, bytes]:
    if name not in cache:
        body: dict[str, Any] = lint_body_of(BOARDS[name])
        cache[name] = all_slices(body)
    return cache[name]


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_goldens_match(name: str, slices: dict[str, dict[str, bytes]]) -> None:
    current = _slices_for(slices, name)
    golden_dir = GOLDEN_DIR / name
    on_disk = {p.stem: p for p in golden_dir.glob("*.json")} if golden_dir.is_dir() else {}
    missing = sorted(set(current) - set(on_disk))
    stale = sorted(set(on_disk) - set(current))
    assert not missing, f"{name}: no golden for {missing}; run scripts/regen_goldens.py"
    assert not stale, f"{name}: golden for rules that are not registered: {stale}"
    for rule_id, data in current.items():
        assert on_disk[rule_id].read_bytes() == data, f"{name}/{rule_id}: golden differs"
