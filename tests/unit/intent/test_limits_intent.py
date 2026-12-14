"""``limits`` entries in the intent: token ids, merge identity, linter findings."""

from __future__ import annotations

from typing import Any

from intent_support import SYM, board, clone, doc, entry

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.intent.evidence import part_fingerprint
from copperlint.intent.lint import CheckContext, check
from copperlint.intent.merge import merge_proposal
from copperlint.rules.params import build_override_index
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve

STATIC, PLACEMENT = board()
RULES = [REGISTRY.get(r) for r in ("PROX-DECAP", "HARD-OVERLAP", "LOOP-AREA")]


def limit(
    id_: str, param: str, value: Any, on: dict[str, Any], rule: str = "PROX-DECAP", **kw: Any
) -> dict[str, Any]:
    return entry(id_, rule=rule, param=param, value=value, on=on, **kw)


def ctx() -> CheckContext:
    return CheckContext(
        static=STATIC, placement=PLACEMENT, rules=RULES, catalog_ids={r.id for r in RULES}, manual_items=set()
    )


def codes(d: dict[str, Any], severity: str | None = None) -> list[str]:
    return sorted(f.code for f in check(d, ctx()) if severity in (None, f.severity))


def with_limits(*entries: dict[str, Any]) -> dict[str, Any]:
    d = clone(doc())
    d["limits"] = list(entries)
    return d


def test_resolved_ids_resolve_without_an_alias() -> None:
    fp = STATIC.footprints[STATIC.index[SYM[1]]]
    assert resolve(STATIC, {}, SYM[1]).row == STATIC.index[SYM[1]]
    assert resolve(STATIC, {}, SYM[1]).via == "sym_path"
    uuid_row = next(i for i, f in enumerate(STATIC.footprints) if f.symbol_path is None)
    key = STATIC.footprints[uuid_row].key
    got = resolve(STATIC, {}, key)
    assert key.startswith("fp:") and got.row == uuid_row and got.via == "fp_uuid"
    assert fp.ref == "U1"
    missing = resolve(STATIC, {}, "/00000000-0000-0000-0000-0000000000ff")
    assert missing.row is None and "no component" in (missing.note or "")
    assert resolve(STATIC, {}, "fp:nope").row is None


def test_merging_the_same_limits_proposal_twice_is_once() -> None:
    base = clone(doc())
    proposal = {
        "schema": "copperlint/intent@0",
        "limits": [limit("L1", "max_distance_mm", 1.5, {"pin": "U_MCU.1"})],
    }
    once = merge_proposal(base, proposal, static=STATIC)
    twice = merge_proposal(once.doc, proposal, static=STATIC)
    assert once.added == ["limits/L1"] and not twice.changed
    assert len(twice.doc["limits"]) == 1


def test_alias_and_resolved_id_name_one_entry() -> None:
    base = clone(doc())
    by_alias = {"limits": [limit("L1", "max_distance_mm", 1.5, {"part": "U_MCU"})]}
    by_id = {"limits": [limit("L9", "max_distance_mm", 1.2, {"part": SYM[1]})]}
    first = merge_proposal(base, by_alias, static=STATIC)
    second = merge_proposal(first.doc, by_id, static=STATIC)
    assert [e["id"] for e in second.doc["limits"]] == ["L1"] or [
        e["value"] for e in second.doc["limits"]
    ] == [1.2]
    assert len(second.doc["limits"]) == 1
    pair_a = {"limits": [limit("P1", "exempt", True, {"pair": ["U_MCU", "C_DEC"]}, rule="HARD-OVERLAP")]}
    pair_b = {"limits": [limit("P2", "exempt", True, {"pair": [SYM[2], "U_MCU"]}, rule="HARD-OVERLAP")]}
    merged = merge_proposal(merge_proposal(base, pair_a, static=STATIC).doc, pair_b, static=STATIC)
    assert len(merged.doc["limits"]) == 1


def test_a_good_limits_entry_is_clean() -> None:
    d = with_limits(
        limit("L1", "max_distance_mm", 1.5, {"pin": "U_MCU.1"}),
        limit("L2", "exempt", True, {"pair": ["U_MCU", "C_DEC"]}, rule="HARD-OVERLAP"),
    )
    found = [c for c in codes(d) if not c.startswith("citation-")]
    assert found == ["hard-case-without-basis", "priorities-missing"]  # L2 exempts a HARD pair


def test_the_checks_the_issue_asks_for() -> None:
    def one(**kw: Any) -> list[str]:
        base: dict[str, Any] = {
            "param": "max_distance_mm",
            "value": 1.5,
            "on": {"part": "U_MCU"},
            "rule": "PROX-DECAP",
        }
        base.update(kw)
        return [c for c in codes(with_limits(limit("L1", **base)), "error") if c != "priorities-missing"]

    assert one() == []
    assert one(param="nope") == ["unknown-param"]
    assert one(rule="NO-RULE") == ["unknown-rule"]
    assert one(value="far") == ["bad-param-value"]
    assert one(on={"group": "groups/G1"}) == ["override-bad-key"]
    unresolved = codes(with_limits(limit("L1", "max_distance_mm", 1.5, {"part": "NOPE"})), "warning")
    assert "override-unresolved" in unresolved and "unknown-name" in unresolved
    assert one(param="epsilon", value=0.1) == ["override-bad-key"]


def test_stale_binding_is_a_warning_and_a_changed_part_is_found() -> None:
    row = STATIC.index[SYM[1]]
    good = {"parts": {SYM[1]: part_fingerprint(STATIC.footprints[row])}}
    bad = {"parts": {SYM[1]: "sha256:" + "1" * 64}}
    fresh = with_limits(limit("L1", "max_distance_mm", 1.5, {"part": "U_MCU"}, bound=good))
    assert "entry-stale" not in codes(fresh)
    stale = with_limits(limit("L1", "max_distance_mm", 1.5, {"part": "U_MCU"}, bound=bad))
    assert "entry-stale" in codes(stale, "warning")
    idx = build_override_index(
        STATIC, {**stale, "limits": [{**stale["limits"][0], "status": "approved"}]}, RULES
    )
    assert [o.stale for o in idx.rows] == [True]


def test_conflicting_approved_values_warn() -> None:
    d = with_limits(
        limit("L1", "max_distance_mm", 1.5, {"part": "U_MCU"}, status="approved"),
        limit("L2", "max_distance_mm", 2.5, {"part": "U_MCU"}, status="approved"),
    )
    for e in d["limits"]:
        e["provenance"] = {"by": "human"}
    assert "override-conflict" in codes(d, "warning")
