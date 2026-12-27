import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

from copperlint.intent.lint import loads_intent

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = ROOT / "schemas"
EXAMPLES = SCHEMAS / "examples"
KINDS = (
    "facts",
    "intent",
    "fab",
    "report",
    "approval-policy",
    "flow",
    "flow-state",
    "assembly",
    "route",
    "variants",
    "placement-map",
)


def load_schema(kind: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / f"{kind}.schema.json").read_text(encoding="utf-8"))


def load_example(kind: str) -> Any:
    matches = sorted(EXAMPLES.glob(f"{kind}.example.*"))
    assert matches, f"no example for {kind}"
    path = matches[0]
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        return json.loads(text)
    return loads_intent(text) if kind == "intent" else yaml.safe_load(text)


def validator(kind: str) -> Draft202012Validator:
    schema = load_schema(kind)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


@pytest.mark.parametrize("kind", KINDS)
def test_schema_header(kind: str) -> None:
    schema = load_schema(kind)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["properties"]["schema"] == {"const": f"copperlint/{kind}@0"}


@pytest.mark.parametrize("kind", KINDS)
def test_example_validates(kind: str) -> None:
    errors = sorted(validator(kind).iter_errors(load_example(kind)), key=str)
    assert not errors, "\n".join(f"{list(e.absolute_path)}: {e.message}" for e in errors)


def test_report_body_hash_matches_canonical_body() -> None:
    report = load_example("report")
    body = json.dumps(
        report["body"], sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    assert report["envelope"]["body_hash"] == "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    "tool",
    [
        "run_placer",
        "move_via",
        "widen_track",
        "reroute_hint",
        "add_tuning",
        "change_layer",
        "change_footprint",
        "add_pour",
        "add_via",
        "add_part",
        "route_net",
    ],
)
def test_routing_fix_actions_accepted(tool: str) -> None:
    doc = _set(load_example("report"), ["body", "violations", 0, "fix", 0, "tool"], tool)
    assert validator("report").is_valid(doc)


def test_fab_applied_value_accepts_text() -> None:
    doc = _set(load_example("report"), ["body", "fab_applied", "edge_clearance", "value"], "forbidden")
    assert validator("report").is_valid(doc)
    doc = _set(load_example("report"), ["body", "fab_applied", "edge_clearance", "value"], [1])
    assert not validator("report").is_valid(doc)


def test_millivolt_unit_accepted() -> None:
    doc = _set(load_example("report"), ["body", "violations", 0, "unit"], "mV")
    assert validator("report").is_valid(doc)


def test_report_rounding_rule_is_stated() -> None:
    assert "ROUNDING RULE" in load_schema("report")["description"]


def _set(doc: Any, path: list[Any], value: Any) -> Any:
    doc = copy.deepcopy(doc)
    node = doc
    for key in path[:-1]:
        node = node[key]
    if value is _DELETE:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return doc


_DELETE = object()

INVALID = [
    ("report", ["schema"], "copperlint/report@1"),
    ("report", ["body", "violations", 0, "tier"], "MANUAL"),
    ("report", ["body", "violations", 0, "magnitude_mm"], _DELETE),
    ("report", ["body", "violations", 1, "cost"], _DELETE),
    ("report", ["body", "violations", 1, "id"], "PROX-DECAP:xyz"),
    ("report", ["body", "violations", 0, "fix", 0, "tool"], "teleport"),
    ("report", ["body", "manual", 1, "attestation"], _DELETE),
    ("report", ["body", "summary", "hard_magnitude"], _DELETE),
    ("report", ["body", "envelope_leak"], 1),
    ("report", ["body", "state_hash"], "abc"),
    ("intent", ["components", "U_MCU"], {}),
    ("intent", ["anchors", 0, "status"], "maybe"),
    ("intent", ["anchors", 0, "provenance", "by"], "robot"),
    ("intent", ["anchors", 0, "overhang_mm"], -1),
    ("intent", ["anchors", 0, "inset_mm"], 0.5),  # beside overhang_mm
    ("intent", ["anchors", 1, "inset_mm"], 0.5),  # no edge
    ("intent", ["hot_loops", 0, "pins"], ["C_IN1.1", "U_BUCK.VIN"]),
    ("intent", ["partitions", 0, "ground_policy"], "whatever"),
    ("intent", ["groups", 0, "unknown_key"], 1),
    ("intent", ["attestations", 0, "verdict"], "ok"),
    ("intent", ["approval_policy"], {}),
    ("intent", ["limits", 0, "on"], {"part": "U_MCU", "net": "GND"}),
    ("intent", ["limits", 0, "on"], {}),
    ("intent", ["limits", 0, "on"], {"pair": ["U_MCU"]}),
    ("intent", ["limits", 0, "on"], {"group": "HotLoops/X"}),
    ("intent", ["limits", 0, "param"], "Max-Distance"),
    ("intent", ["limits", 0, "value"], None),
    ("intent", ["limits", 0, "rule"], _DELETE),
    ("intent", ["limits", 0, "citations", 0, "doc"], _DELETE),  # neither doc nor ref_text
    ("intent", ["limits", 0, "citations", 0, "quote"], "twelve chars"[:-1]),  # 11 characters
    ("intent", ["limits", 0, "citations", 0, "page"], 0),
    ("intent", ["limits", 0, "bound", "parts"], {"U_MCU": "sha256:" + "0" * 64}),  # an alias is not an id
    ("intent", ["limits", 0, "bound", "parts"], {"/5d1e7c2a-0000": "not-a-hash"}),
    ("intent", ["limits", 0, "unknown_key"], 1),
    ("intent", ["constraints", 0, "purpose"], _DELETE),
    ("intent", ["constraints", 0, "kind"], "CON-FLY"),
    ("intent", ["constraints", 0, "mode"], "keep_around"),
    ("intent", ["constraints", 0, "polygon_mm"], _DELETE),
    ("intent", ["constraints", 0, "citations"], [{"quote": "within two millimetres"}]),
    ("intent", ["constraints", 0, "frame"], "world"),
    ("intent", ["constraints", 0, "components"], []),
    ("intent", ["hot_loops", 0, "params"], {"mode": "sideways"}),
    ("intent", ["hot_loops", 0, "params"], {"unknown": 1}),
    ("fab", ["values", "min_clearance"], {"unit": "mm"}),
    ("fab", ["source", "retrieved"], _DELETE),
    ("fab", ["via_in_pad", "policy"], "sometimes"),
    ("report", ["body", "violations", 0, "unit"], "kV"),
    ("report", ["body", "summary", "by_rule", "HARD-OVERLAP", "instances_fired"], -1),
    ("intent", ["diff_pairs", 0, "n"], _DELETE),
    ("intent", ["diff_pairs", 0, "gap_mm"], 0),
    ("intent", ["current_paths", 0, "current_a"], -1),
    ("intent", ["current_paths", 0, "from"], "J_USB"),
    ("intent", ["kelvin", 0, "sense_pins"], []),
    ("intent", ["decap", "allow_bottom_under_ic"], "yes"),
    ("intent", ["anchors", 0, "external"], "yes"),
    ("intent", ["net_classes", 1, "loads", 0, "pin"], "U_MCU"),
    ("fab", ["assembly", "spacing", 0, "pair"], ["qfp"]),
    ("fab", ["assembly", "spacing", 0, "unit"], "deg"),
    ("fab", ["source", "quote"], []),
    ("facts", ["components", 0, "id"], "U1"),
    ("facts", ["decap_candidates", 0, "class"], "maybe"),
    ("facts", ["unknowns"], _DELETE),
    ("assembly", ["schema"], "copperlint/assembly@1"),
    ("assembly", ["clusters", 0, "id"], "1-starts-with-digit"),
    ("assembly", ["clusters", 0, "id"], "x" * 49),
    ("assembly", ["clusters", 2, "parent"], "bad id!"),
    ("assembly", ["clusters", 2, "kind"], "teapot"),
    ("assembly", ["clusters", 2, "domain"], "rf"),
    ("assembly", ["clusters", 2, "status"], "done"),
    ("assembly", ["clusters", 2, "origin"], "robot"),
    ("assembly", ["clusters", 2, "order"], 10000),
    ("assembly", ["clusters", 2, "order"], -1),
    ("assembly", ["clusters", 2, "slack_mm"], 50.5),
    ("assembly", ["clusters", 2, "slack_mm"], -0.1),
    ("assembly", ["clusters", 2, "member_slack_mm"], {"/5d1e7c2a-0000-4000-8000-000000000041": 51}),
    ("assembly", ["clusters", 2, "seed"], {"ref": "U4"}),
    ("assembly", ["clusters", 2, "members", 0, "id"], "U4"),
    ("assembly", ["clusters", 2, "members", 0, "extra"], 1),
    ("assembly", ["clusters", 2, "members"], _DELETE),
    ("assembly", ["clusters", 2, "region"], "bad id!"),
    ("assembly", ["params", "stage_slack", "assemble"], 11),
    ("assembly", ["params", "staging", "at"], "inside"),
    ("assembly", ["params", "unknown"], 1),
    ("assembly", ["regions", 0, "polygon_mm"], [[0, 0], [1, 1]]),
    ("assembly", ["regions", 0, "polygon_mm"], [[0, 0], [1, 0], [2001, 5]]),
    ("assembly", ["regions", 0, "polygon_mm"], [[i, i % 7] for i in range(65)]),
    ("assembly", ["regions", 0, "edge_band"], {"edge": "N", "depth_mm": 8}),  # with polygon_mm: not xor
    ("assembly", ["regions", 1, "edge_band", "depth_mm"], 0),
    ("assembly", ["regions", 1, "edge_band", "depth_mm"], 100.5),
    ("assembly", ["regions", 1, "edge_band", "edge"], "up"),
    ("assembly", ["regions", 1, "polygon_mm"], [[0, 0], [1, 0], [1, 1]]),  # with edge_band: not xor
    ("assembly", ["review", "state"], "approved"),
    ("assembly", ["plan_hash"], "sha256:abc"),
    ("assembly", ["board", "file"], 7),
]


@pytest.mark.parametrize(("kind", "path", "value"), INVALID)
def test_invalid_mutation_rejected(kind: str, path: list[Any], value: Any) -> None:
    doc = _set(load_example(kind), path, value)
    assert not validator(kind).is_valid(doc)


VALID = [
    ("intent", ["limits", 0, "on"], {"part": "/5d1e7c2a-0000-4000-8000-000000000001"}),
    ("intent", ["limits", 0, "on"], {"part": "fp:9b0f3e11-0000-4000-8000-000000000101"}),
    ("intent", ["limits", 0, "on"], {"pin": "/5d1e7c2a-0000-4000-8000-000000000001.14"}),
    ("intent", ["limits", 0, "on"], {"net": "+3V3"}),
    ("intent", ["limits", 0, "on"], {"pair": ["U_MCU.14", "C_IN1"]}),
    ("intent", ["limits", 0, "on"], {"group": "hot_loops/BUCK_IN_LOOP"}),
    ("intent", ["limits", 0, "value"], True),
    (
        "intent",
        ["limits", 0, "citations", 0],
        {"ref_text": "datasheet section 7.3", "quote": "within two millimetres"},
    ),
    ("intent", ["hot_loops", 0, "params"], {"mode": "routed", "max_area_mm2": 12.5}),
    ("intent", ["constraints", 0, "frame"], "board"),
    ("intent", ["constraints", 0, "components"], ["U_BUCK", "J_USB"]),
    (
        "intent",
        ["constraints", 0, "citations"],
        [{"ref_text": "app note 4.2", "quote": "keep clear of the antenna"}],
    ),
    (
        "intent",
        ["rules", "PROX-DECAP", "citations"],
        [{"doc": "sha256:" + "a" * 64, "quote": "within 2 mm of the pin"}],
    ),
]


@pytest.mark.parametrize(("kind", "path", "value"), VALID)
def test_valid_mutation_accepted(kind: str, path: list[Any], value: Any) -> None:
    doc = _set(load_example(kind), path, value)
    errors = [e.message for e in validator(kind).iter_errors(doc)]
    assert not errors, errors
