"""Helpers for the native-kernel tests: run a call with the optional native module switched off."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

from copperlint import _native

T = TypeVar("T")


@contextmanager
def python_only() -> Iterator[None]:
    """Inside the block every kernel runs its Python code (what ``COPPERLINT_NO_NATIVE=1`` does)."""
    saved = _native.NATIVE
    _native.NATIVE = None
    try:
        yield
    finally:
        _native.NATIVE = saved


def both(fn: Callable[[], T]) -> tuple[T, T]:
    """``(result with the native module, result in pure Python)`` of the same call."""
    fast = fn()
    with python_only():
        slow = fn()
    return fast, slow


def native_module() -> Any:
    """The native module in use; the caller has already skipped the test when there is none."""
    return _native.NATIVE
