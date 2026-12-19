"""Canonical JSON and the ids of a variants set. Pure.

``vid`` names one run (base, scope, strategy, seed), ``set`` one request on one base, ``moves_hash`` the
poses a run changed. All are short hex digests of canonical JSON (sorted keys, no spaces, UTF-8).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any, Final

HEX: Final = 10


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(obj: Any) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def variant_id(base: Mapping[str, Any], scope: Any, strategy: Mapping[str, Any], seed: int) -> str:
    return "va-" + _digest({"base": base, "scope": scope, "strategy": strategy, "seed": seed})[:HEX]


def set_id(base: Mapping[str, Any], scope: Any, request: Mapping[str, Any]) -> str:
    return "vs-" + _digest({"base": base, "scope": scope, "request": request})[:HEX]


def moves_hash(moves: Sequence[Mapping[str, Any]]) -> str:
    """Hash of the canonical moves list, in key order so the same poses always hash alike."""
    return "sha256:" + _digest(sorted(moves, key=lambda m: str(m["id"])))


def run_seed(base_seed: int, scope: str, kind: str, index: int) -> int:
    """``seed_i`` of a run: the same formula as the assembler's ``step_seed`` over ``va:<scope>:<kind>``."""
    d = hashlib.sha256(f"{base_seed}:va:{scope}:{kind}:{index}".encode()).digest()
    return int.from_bytes(d[:8], "big") % (2**31)
