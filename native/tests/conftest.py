"""Differential tests of the optional native kernels. They skip when ``copperlint_native`` is not built.

Run: ``uv run pytest native/tests -q`` after ``maturin develop`` has built the module.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shim"))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "native: needs the optional copperlint_native module")


@pytest.fixture(scope="session")
def native():  # type: ignore[no-untyped-def]
    return pytest.importorskip("copperlint_native")
