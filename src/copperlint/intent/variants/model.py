"""The ``copperlint/variants@0`` contract in code: structural validation, load, canonical dump, stale check,
unit conversion. Pure: the daemon reads and writes the files (temp + replace), this module only parses and
formats text.

Canonical form: sorted keys, ``(",", ":")``, UTF-8, LF, one trailing newline. Lengths are mm in the file
(nm / 1e6), angles degrees (mdeg / 1000); inside the code they stay int nm and mdeg (I-8).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final, cast

from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.solver.variants.ids import canonical
from copperlint.solver.variants.plan import N_MAX, N_MIN, STRATEGIES, TOP_K_MAX

SCHEMA: Final = "copperlint/variants@0"
KINDS: Final = ("index", "variant", "route")
STATUSES: Final = ("ready", "failed", "capped")
BASE_KEYS: Final = ("state_hash", "plan_hash", "intent_hash", "fab_hash", "kernel_version")
STALE_ORDER: Final = ("state", "plan", "intent", "fab")


class VariantsError(ValueError):
    """The document breaks the contract; the message names the path."""


def _need(ok: bool, path: str, what: str) -> None:
    if not ok:
        raise VariantsError(f"{path}: {what}")


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _mapping(v: Any, path: str) -> Mapping[str, Any]:
    _need(isinstance(v, Mapping), path, "must be an object")
    return v


def _keys(d: Mapping[str, Any], path: str, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> None:
    for k in required:
        _need(k in d, path, f"missing {k!r}")
    for k in d:
        _need(k in required or k in optional, path, f"unknown key {k!r}")


def _id(v: Any, prefix: str, path: str) -> None:
    _need(isinstance(v, str) and v.startswith(prefix) and len(v) == len(prefix) + 10, path, f"bad id {v!r}")
    assert isinstance(v, str)
    _need(all(c in "0123456789abcdef" for c in v[len(prefix) :]), path, f"bad id {v!r}")


def _base(v: Any, path: str) -> None:
    d = _mapping(v, path)
    _keys(d, path, BASE_KEYS)
    for k in BASE_KEYS:
        if k == "plan_hash" and d[k] is None:
            continue
        _need(isinstance(d[k], str) and bool(d[k]), f"{path}.{k}", "must be a non-empty string")


def _score(v: Any, path: str) -> None:
    d = _mapping(v, path)
    _keys(d, path, ("hard", "hard_mag", "soft", "by_rule"))
    _need(_is_int(d["hard"]) and d["hard"] >= 0, f"{path}.hard", "non-negative integer")
    _need(_is_num(d["hard_mag"]) and d["hard_mag"] >= 0, f"{path}.hard_mag", "non-negative number")
    _need(_is_num(d["soft"]) and d["soft"] >= 0, f"{path}.soft", "non-negative number")
    by = _mapping(d["by_rule"], f"{path}.by_rule")
    _need(len(by) <= 12, f"{path}.by_rule", "at most 12 rules")
    for rule, row in by.items():
        _need(
            isinstance(row, list) and len(cast("list[Any]", row)) == 3,
            f"{path}.by_rule.{rule}",
            "[n, mag_mm, soft]",
        )
        _need(_is_int(row[0]) and _is_num(row[1]) and _is_num(row[2]), f"{path}.by_rule.{rule}", "numbers")


def _metrics(v: Any, path: str) -> None:
    d = _mapping(v, path)
    _keys(
        d, path, ("moved", "spread_ratio", "hpwl_mm", "rudy_peak", "rudy_overflow_tiles", "coarse", "route")
    )
    _need(_is_int(d["moved"]) and d["moved"] >= 0, f"{path}.moved", "non-negative integer")
    coarse = _mapping(d["coarse"], f"{path}.coarse")
    _keys(coarse, f"{path}.coarse", ("open", "connections"))
    _need(_is_int(coarse["open"]) and _is_int(coarse["connections"]), f"{path}.coarse", "integers")
    route = d["route"]
    if route is not None:
        r = _mapping(route, f"{path}.route")
        _keys(
            r,
            f"{path}.route",
            ("completion", "vias", "open", "length_mm", "route_open", "routed_key"),
            ("force_closed",),
        )
        if "force_closed" in r:
            _need(
                _is_int(r["force_closed"]) and r["force_closed"] >= 0,
                f"{path}.route.force_closed",
                "non-negative integer",
            )
        key: Any = r["routed_key"]
        _need(
            isinstance(key, list) and len(cast("list[Any]", key)) == 3, f"{path}.route.routed_key", "3 items"
        )


def _row(v: Any, path: str) -> None:
    d = _mapping(v, path)
    _keys(
        d,
        path,
        ("id", "rank", "label", "strategy", "seed", "status", "moves_hash", "score", "metrics", "rank_basis"),
    )
    _id(d["id"], "va-", f"{path}.id")
    _need(_is_int(d["rank"]) and d["rank"] >= 1, f"{path}.rank", "integer >= 1")
    _need(d["strategy"] in STRATEGIES, f"{path}.strategy", "unknown strategy")
    _need(_is_int(d["seed"]), f"{path}.seed", "integer")
    _need(d["status"] in STATUSES, f"{path}.status", "unknown status")
    _need(d["rank_basis"] in ("coarse", "routed"), f"{path}.rank_basis", "coarse or routed")
    _score(d["score"], f"{path}.score")
    _metrics(d["metrics"], f"{path}.metrics")


def _scope(v: Any, path: str) -> None:
    d = _mapping(v, path)
    if "board" in d:
        _need(d == {"board": True}, path, "board scope is {board: true}")
    else:
        _keys(d, path, ("cluster",))
        _need(isinstance(d["cluster"], str) and bool(d["cluster"]), f"{path}.cluster", "non-empty string")


def _request(v: Any, path: str) -> None:
    d = _mapping(v, path)
    _keys(d, path, ("n", "strategies", "route_top_k", "seed", "mode"))
    _need(_is_int(d["n"]) and N_MIN <= d["n"] <= N_MAX, f"{path}.n", f"{N_MIN}..{N_MAX}")
    _need(_is_int(d["route_top_k"]) and 0 <= d["route_top_k"] <= TOP_K_MAX, f"{path}.route_top_k", "0..3")
    _need(_is_int(d["seed"]), f"{path}.seed", "integer")
    _need(isinstance(d["strategies"], list), f"{path}.strategies", "array")
    _need(all(s in STRATEGIES for s in d["strategies"]), f"{path}.strategies", "unknown strategy")


def validate(doc: Any) -> str:
    """Check ``doc`` against the contract (structure; the JSON Schema file is the full statement). Returns
    its kind. Raises ``VariantsError``."""
    d = _mapping(doc, "$")
    _need(d.get("schema") == SCHEMA, "$.schema", f"must be {SCHEMA!r}")
    kind = d.get("kind")
    _need(kind in KINDS, "$.kind", "index, variant or route")
    _id(d.get("set"), "vs-", "$.set")
    _base(d.get("base"), "$.base")
    if kind == "index":
        _keys(
            d,
            "$",
            ("schema", "kind", "set", "scope", "base", "request", "variants", "dropped", "picked"),
            ("reference", "kept", "note"),
        )
        _scope(d["scope"], "$.scope")
        _request(d["request"], "$.request")
        _need(isinstance(d["variants"], list), "$.variants", "array")
        for i, row in enumerate(d["variants"]):
            _row(row, f"$.variants[{i}]")
        ranks = [r["rank"] for r in d["variants"]]
        _need(ranks == list(range(1, len(ranks) + 1)), "$.variants", "rows must be in rank order 1..n")
        _need(isinstance(d["dropped"], list), "$.dropped", "array")
        for i, x in enumerate(d["dropped"]):
            _keys(_mapping(x, f"$.dropped[{i}]"), f"$.dropped[{i}]", ("id", "same_as"))
        if "reference" in d:  # the board as it is: scored like a row, no moves, never picked
            ref = _mapping(d["reference"], "$.reference")
            _keys(ref, "$.reference", ("label", "moves_hash", "score", "metrics"))
            _need(isinstance(ref["label"], str), "$.reference.label", "string")
            _need(
                isinstance(ref["moves_hash"], str) and bool(ref["moves_hash"]),
                "$.reference.moves_hash",
                "hash",
            )
            _score(ref["score"], "$.reference.score")
            _metrics(ref["metrics"], "$.reference.metrics")
        if "kept" in d:  # clusters of the scope the runs left where they are, with the reason
            _need(isinstance(d["kept"], list), "$.kept", "array")
            for i, x in enumerate(d["kept"]):
                k = _mapping(x, f"$.kept[{i}]")
                _keys(k, f"$.kept[{i}]", ("cluster", "reason"))
                _need(
                    all(isinstance(k[f], str) and k[f] for f in ("cluster", "reason")),
                    f"$.kept[{i}]",
                    "strings",
                )
        if "note" in d:  # why the set has fewer runs (a group inside another group: one)
            _need(isinstance(d["note"], str) and 0 < len(d["note"]) <= 300, "$.note", "1 to 300 characters")
        if d["picked"] is not None:
            p = _mapping(d["picked"], "$.picked")
            _keys(p, "$.picked", ("id", "by", "at", "txn", "state_hash_after"), ("login",))
            _need(p["id"] in {r["id"] for r in d["variants"]}, "$.picked.id", "not in variants")
            _need(type(p["txn"]) is int and p["txn"] >= 0, "$.picked.txn", "integer")
    elif kind == "variant":
        _keys(
            d,
            "$",
            (
                "schema",
                "kind",
                "set",
                "id",
                "base",
                "strategy",
                "seed",
                "status",
                "deterministic",
                "moves",
                "score",
                "metrics",
            ),
            ("error", "bodies", "statuses", "local", "on_copper"),
        )
        _id(d["id"], "va-", "$.id")
        s = _mapping(d["strategy"], "$.strategy")
        _keys(s, "$.strategy", ("kind", "params"))
        _need(s["kind"] in STRATEGIES, "$.strategy.kind", "unknown strategy")
        _need(d["status"] in STATUSES, "$.status", "unknown status")
        _need(isinstance(d["deterministic"], bool), "$.deterministic", "boolean")
        _need(isinstance(d["moves"], list), "$.moves", "array")
        keys: list[str] = []
        for i, m in enumerate(d["moves"]):
            md = _mapping(m, f"$.moves[{i}]")
            _keys(md, f"$.moves[{i}]", ("id", "x_mm", "y_mm", "rot_deg"))
            _need(
                _is_num(md["x_mm"]) and _is_num(md["y_mm"]) and _is_num(md["rot_deg"]),
                f"$.moves[{i}]",
                "numbers",
            )
            keys.append(str(md["id"]))
        _need(len(set(keys)) == len(keys), "$.moves", "a key moves once")
        if "error" in d:
            err = _mapping(d["error"], "$.error")
            _keys(err, "$.error", ("code", "message"))
            _need(all(isinstance(err[k], str) for k in ("code", "message")), "$.error", "strings")
        if "on_copper" in d:  # progress.on_copper entries a pick writes (null: the entry goes)
            oc = _mapping(d["on_copper"], "$.on_copper")
            for k, e in oc.items():
                _need(e is None or isinstance(e, Mapping), f"$.on_copper.{k}", "an object or null")
        _score(d["score"], "$.score")
        _metrics(d["metrics"], "$.metrics")
    else:
        _keys(d, "$", ("schema", "kind", "set", "id", "base", "coarse", "rudy", "full"), ("full_note",))
        _id(d["id"], "va-", "$.id")
        if "full_note" in d:
            note = d["full_note"]
            _need(
                isinstance(note, str) and 0 < len(note) <= 300,
                "$.full_note",
                "a string of 1 to 300 characters",
            )
            _need(d["full"] is None, "$.full_note", "only when there is no full route")
    return str(kind)


def dumps(doc: Mapping[str, Any]) -> str:
    """Canonical text of a valid document (validated first)."""
    validate(doc)
    return canonical(doc) + "\n"


def loads(text: str) -> dict[str, Any]:
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise VariantsError(f"$: not JSON ({e.msg})") from e
    validate(doc)
    return doc


def stale_reason(base: Mapping[str, Any], current: Mapping[str, Any]) -> str | None:
    """First of state, plan, intent, fab whose hash differs from ``current`` (computed on read, never
    written). A ``kernel_version`` change stales route data only, so it is not a reason here."""
    for name in STALE_ORDER:
        key = f"{name}_hash"
        if base.get(key) != current.get(key):
            return name
    return None


def route_stale(base: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    return stale_reason(base, current) is not None or base.get("kernel_version") != current.get(
        "kernel_version"
    )


def move_doc(key: str, x_nm: int, y_nm: int, rot_mdeg: int) -> dict[str, Any]:
    """One move in file units."""
    return {"id": key, "x_mm": nm_to_mm(x_nm), "y_mm": nm_to_mm(y_nm), "rot_deg": rot_mdeg / 1000}


def move_pose(move: Mapping[str, Any]) -> tuple[int, int, int]:
    """(x nm, y nm, rot mdeg) of a file move."""
    return mm_to_nm(move["x_mm"]), mm_to_nm(move["y_mm"]), round(float(move["rot_deg"]) * 1000)
