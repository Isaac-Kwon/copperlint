"""Tests of the optional native kernels. Each file skips when ``copperlint_native`` is not built.

Run them against a build (see native/README.md), then ``uv run --no-sync pytest tests/native``.
"""

import os

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "native: needs the optional copperlint_native module")


@pytest.fixture(autouse=True)
def _native_in_use() -> None:
    """The tests mean the native side: skip without a build or with ``COPPERLINT_NO_NATIVE=1``, and fail on
    a build whose kernel version this code does not accept (it would silently run Python against Python)."""
    from copperlint import _native

    if os.environ.get("COPPERLINT_NO_NATIVE") == "1":
        pytest.skip("COPPERLINT_NO_NATIVE=1")
    mod = pytest.importorskip("copperlint_native")
    assert _native.NATIVE is mod, "copperlint_native is built with another KERNEL_VERSION: rebuild it"
