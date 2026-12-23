"""The optional ``copperlint_native`` module (Rust kernels), loaded once.

Every kernel has a pure-Python reference next to its caller; the caller asks ``NATIVE`` at call time and runs
the Python code when it is ``None`` or when the native side declines (returns ``None``, raises
``OverflowError``). Results are the same either way. ``COPPERLINT_NO_NATIVE=1`` forces the Python code.
A module whose ``KERNEL_VERSION`` differs from ``KERNEL_VERSION`` here is ignored, so a stale build can
never answer for a kernel it does not have.
"""

from __future__ import annotations

import importlib
import os
from typing import Any, Final

__all__ = ["BAD_ARGUMENT", "KERNEL_VERSION", "NATIVE", "available", "load"]

KERNEL_VERSION: Final = 14
"""Version of the native kernels this code expects (bumped with any change of a kernel's meaning)."""

BAD_ARGUMENT: Final = (TypeError, ValueError, OverflowError, BufferError)
"""What a native call raises for an argument it cannot take; the caller then runs the Python code."""


def load() -> Any:
    """The native module, or ``None``: not built, ``COPPERLINT_NO_NATIVE=1``, or another kernel version."""
    if os.environ.get("COPPERLINT_NO_NATIVE") == "1":
        return None
    try:
        mod = importlib.import_module("copperlint_native")
    except ImportError:
        return None
    return mod if getattr(mod, "KERNEL_VERSION", None) == KERNEL_VERSION else None


NATIVE: Any = load()
"""The module in use. Tests set this to ``None`` (monkeypatch) to run the Python reference."""


def available() -> bool:
    return NATIVE is not None
