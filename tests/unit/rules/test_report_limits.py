"""The report says where each limit came from: ``limit_source``, ``overrides`` and their counts."""

from __future__ import annotations

import copy
import json
from typing import Any

from hard_boards import MM, Part, build
from jsonschema import Draft202012Validator, FormatChecker

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.intent.evidence import part_fingerprint
from copperlint.rules.engine import lint, lint_body
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULES = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
PROV = {"by": "human", "source": "tester"}


def limit(id_: str, rule: str, param: str, value: Any, on: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "id": id_, "rule": rule, "param": param, "value": value, "on": on,
        "provenance": PROV, "status": "approved", **extra,
    }  # fmt: skip


def scene(intent: dict[str, Any] | None = None) -> tuple[Any, Any, Any, dict[str, Any]]:
    static, placement, routing = build(
        [
            Part("A", 2 * MM, 2 * MM, 2 * MM, 2 * MM),
            Part("B", 2 * MM, 2 * MM, 3 * MM, 2 * MM),
            Part("C", MM, MM, 9 * MM, 9 * MM),
        ]
    )
    return static, placement, routing, intent or {}


def body_of(intent: dict[str, Any]) -> dict[str, Any]:
    static, placement, routing, doc = scene(intent)
    return lint_body(static, placement, routing, doc, {}, RULES)


def overlap_rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [v for v in body["violations"] if v["rule"] == "HARD-OVERLAP"]


def validator() -> Draft202012Validator:
    from pathlib import Path

    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas" / "report.schema.json").read_text("utf-8")
    )
    return Draft202012Validator(schema, format_checker=FormatChecker())


def test_a_violation_names_the_layer_of_its_limit_and_the_report_validates() -> None:
    body = body_of({})
    (v,) = overlap_rows(body)
    src = v["limit_source"]
    assert (src["param"], src["layer"]) == ("min_penetration_mm", "default")
    assert "entry" not in src and "intent_entry" not in v
    static, placement, routing, doc = scene(
        {
            "rules": {
                "HARD-OVERLAP": {
                    "provenance": PROV,
                    "status": "approved",
                    "params": {"min_penetration_mm": 0.1},
                }
            }
        }
    )
    report = lint(static, placement, routing, doc, {}, RULES, generated_at="2026-01-01T00:00:00Z")
    (v2,) = overlap_rows(report["body"])
    assert v2["limit_source"]["layer"] == "board" and v2["limit_source"]["entry"] == "rules/HARD-OVERLAP"
    errors = [e.message for e in validator().iter_errors(report)]
    assert not errors, errors


def test_an_instance_value_is_named_with_its_entry_and_key() -> None:
    body = body_of(
        {
            "limits": [
                limit(
                    "L1",
                    "HARD-OVERLAP",
                    "min_penetration_mm",
                    0.1,
                    {"pair": ["A", "B"]},
                    citations=[
                        {"doc": "sha256:" + "a" * 64, "page": 4, "quote": "a quote that is long enough"}
                    ],
                )
            ]
        }
    )
    (v,) = overlap_rows(body)
    src = v["limit_source"]
    assert (src["layer"], src["entry"], src["cited"]) == ("instance", "limits/L1", True)
    assert src["key"].startswith("pair:") and src["key"] in src["keys"]
    (row,) = body["overrides"]
    assert row["citations"] == [{"doc": "sha256:" + "a" * 64, "page": 4}] and row["cited"] is True


def test_override_states_and_counts() -> None:
    static, *_ = scene()
    c = static.footprints[next(i for i, f in enumerate(static.footprints) if f.ref == "C")]
    intent = {
        "priorities": {"rules": {"PROX-DECAP": "off"}},
        "limits": [
            limit("EX", "HARD-OVERLAP", "exempt", True, {"pair": ["A", "B"]}),
            limit("P1", "HARD-OVERLAP", "min_penetration_mm", 0.1, {"part": "A"}),
            limit("P2", "HARD-OVERLAP", "min_penetration_mm", 0.3, {"part": "A"}),
            limit("UN", "HARD-ANCHOR", "tolerance_mm", 0.2, {"part": "C"}),
            limit(
                "ST",
                "HARD-OVERLAP",
                "min_penetration_mm",
                0.2,
                {"part": "C"},
                bound={"parts": {c.key: "sha256:" + "0" * 64}},
            ),
            limit("OFF", "PROX-DECAP", "max_distance_mm", 2.0, {"part": "C"}),
        ],
    }  # fmt: skip
    body = body_of(intent)
    states = {r["entry"]: r["state"] for r in body["overrides"]}
    assert states == {
        "limits/EX": "applied", "limits/P1": "applied", "limits/P2": "shadowed",
        "limits/UN": "unused", "limits/ST": "stale", "limits/OFF": "inactive",
    }  # fmt: skip
    assert body["summary"]["overrides"] == {
        "applied": 2,
        "shadowed": 1,
        "unused": 1,
        "stale": 1,
        "inactive": 1,
    }
    assert overlap_rows(body) == []  # the pair is exempt
    kinds = sorted(u["kind"] for u in body["summary"]["unknowns"])
    assert "override_conflict" in kinds and "override_stale" in kinds
    keys = [(r["entry"], r["rule"], r["param"], r["key"]) for r in body["overrides"]]
    assert keys == sorted(keys)


def test_same_inputs_same_bytes_and_reordering_changes_only_the_hashes() -> None:
    static, *_ = scene()
    a = {
        "limits": [
            limit("L1", "HARD-OVERLAP", "min_penetration_mm", 0.1, {"part": "A"}),
            limit("L2", "HARD-ANCHOR", "tolerance_mm", 0.2, {"part": "C"}),
        ]
    }
    again = json.dumps(body_of(a), sort_keys=True)
    assert again == json.dumps(body_of(a), sort_keys=True)
    b = copy.deepcopy(a)
    b["limits"].reverse()
    b["components"] = {"ALIAS_A": {"ref": "A"}}  # pyright: ignore[reportArgumentType]
    b["limits"][1]["on"] = {"part": "ALIAS_A"}  # the same part, named by an alias
    one, two = body_of(a), body_of(b)
    for body in (one, two):
        body["inputs"].pop("intent_hash")
        body.pop("state_hash")
    assert json.dumps(one, sort_keys=True) == json.dumps(two, sort_keys=True)


def test_a_clean_run_has_empty_override_counts() -> None:
    body = body_of({})
    assert body["overrides"] == [] and body["summary"]["overrides"] == {
        "applied": 0, "shadowed": 0, "unused": 0, "stale": 0, "inactive": 0
    }  # fmt: skip
    assert part_fingerprint  # imported for the stale case above
