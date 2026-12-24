import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from copperlint.intent.variants.model import (
    VariantsError,
    dumps,
    loads,
    move_doc,
    move_pose,
    route_stale,
    stale_reason,
    validate,
)

from .helpers import BASE, index, metrics, score, variant

SCHEMA = Path(__file__).resolve().parents[3] / "schemas" / "variants.schema.json"


def test_valid_docs_and_roundtrip() -> None:
    for doc, kind in ((index(), "index"), (variant(), "variant")):
        assert validate(doc) == kind
        text = dumps(doc)
        assert text.endswith("}\n") and "\r" not in text and ": " not in text
        assert loads(text) == doc
        assert dumps(loads(text)) == text


def test_dumps_is_key_order_independent() -> None:
    doc = index()
    assert dumps(doc) == dumps(dict(reversed(list(doc.items()))))


def test_rejects() -> None:
    def broken(fn):  # type: ignore[no-untyped-def]
        doc = index()
        fn(doc)
        with pytest.raises(VariantsError):
            validate(doc)

    broken(lambda d: d.update(schema="copperlint/variants@1"))
    broken(lambda d: d.update(extra=1))
    broken(lambda d: d["variants"][0].update(id="va-xyz"))
    broken(lambda d: d["variants"].reverse())
    broken(lambda d: d["request"].update(n=20))
    broken(lambda d: d["variants"][0]["strategy"].__class__ and d["variants"][0].update(strategy="side"))
    broken(
        lambda d: d.update(
            picked={"id": "va-0000000000", "by": "u", "at": "t", "txn": 7, "state_hash_after": "h"}
        )
    )
    with pytest.raises(VariantsError):
        loads("{not json")


def test_variant_moves_unique_key() -> None:
    v = variant()
    v["moves"].append(copy.deepcopy(v["moves"][0]))
    with pytest.raises(VariantsError):
        validate(v)


def test_stale_reason() -> None:
    assert stale_reason(BASE, BASE) is None
    assert stale_reason(BASE, {**BASE, "plan_hash": "x"}) == "plan"
    assert stale_reason(BASE, {**BASE, "state_hash": "x", "fab_hash": "y"}) == "state"
    assert stale_reason(BASE, {**BASE, "fab_hash": "y"}) == "fab"
    kernel = {**BASE, "kernel_version": "9"}
    assert stale_reason(BASE, kernel) is None and route_stale(BASE, kernel)


def test_units_roundtrip() -> None:
    m = move_doc("kicad:U1", 12_345_678, -2_000_000, 90_500)
    assert m == {"id": "kicad:U1", "x_mm": 12.345678, "y_mm": -2.0, "rot_deg": 90.5}
    assert move_pose(json.loads(json.dumps(m))) == (12_345_678, -2_000_000, 90_500)


def test_docs_match_json_schema() -> None:
    v = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    for doc in (index(), variant(), index(3)):
        assert not list(v.iter_errors(doc))
    bad = index()
    bad["variants"][0]["strategy"] = "side"
    assert list(v.iter_errors(bad))


def _with_reference(doc: dict) -> dict:  # type: ignore[type-arg]
    doc["reference"] = {
        "label": "now",
        "moves_hash": "sha256:" + "0" * 64,
        "score": score(),
        "metrics": metrics(),
    }
    doc["kept"] = [{"cluster": "c-power", "reason": "copper"}]
    return doc


def test_index_reference_row_and_kept_clusters() -> None:
    doc = _with_reference(index())
    assert validate(doc) == "index"
    assert not list(Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8"))).iter_errors(doc))
    for bad in (
        lambda d: d["reference"].update(moves=[]),
        lambda d: d["reference"].pop("score"),
        lambda d: d["kept"].append({"cluster": "x"}),
        lambda d: d["kept"].append({"cluster": "", "reason": "copper"}),
    ):
        broken = _with_reference(index())
        bad(broken)
        with pytest.raises(VariantsError):
            validate(broken)


def test_a_picked_index_follows_the_schema_and_the_validator() -> None:
    v = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    doc = index()
    pick = {
        "id": doc["variants"][0]["id"],
        "by": "u",
        "at": "t",
        "txn": 7,
        "state_hash_after": BASE["state_hash"],
    }
    doc["picked"] = pick
    assert validate(doc) == "index"
    assert not list(v.iter_errors(doc))
    for bad in ("7", -1, 1.5, True):
        doc["picked"] = {**pick, "txn": bad}
        assert list(v.iter_errors(doc))
        with pytest.raises(VariantsError):
            validate(doc)


def _forced_route() -> dict:  # type: ignore[type-arg]
    return {
        "completion": 1.0,
        "vias": 2,
        "open": 0,
        "length_mm": 12.5,
        "route_open": 0,
        "routed_key": [0, 0.0, 1.5],
        "force_closed": 3,
    }


def test_route_metrics_may_carry_force_closed() -> None:
    schema = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    v = variant()
    v["metrics"] = metrics(route=_forced_route())
    doc = index()
    doc["variants"][0]["metrics"] = metrics(route=_forced_route())
    for d in (v, doc):
        assert validate(d)
        assert loads(dumps(d)) == d
        assert not list(schema.iter_errors(d))
    for bad in (-1, 1.5, "3"):
        v["metrics"]["route"]["force_closed"] = bad
        with pytest.raises(VariantsError):
            validate(v)


def test_a_set_note_a_run_error_and_on_copper_follow_the_schema_and_the_validator() -> None:
    schema = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    doc = index()
    doc["note"] = "one candidate"
    v = variant()
    v["error"] = {"code": "stopped", "message": "the run stopped: copper"}
    v["on_copper"] = {"k1": {"pose": [1, 2, 0, 0], "copper": [[1, 2]]}, "k2": None}
    for d in (doc, v):
        assert validate(d) and loads(dumps(d)) == d
        assert not list(schema.iter_errors(d))
    for bad in (
        lambda d: d.update(error="the run stopped"),  # the error is an object, as the schema says
        lambda d: d.update(error={"code": "x"}),
        lambda d: d.update(on_copper={"k1": 3}),
    ):
        broken = copy.deepcopy(v)
        bad(broken)
        assert list(schema.iter_errors(broken))
        with pytest.raises(VariantsError):
            validate(broken)
    for note in ("", "x" * 301):
        broken = {**doc, "note": note}
        assert list(schema.iter_errors(broken))
        with pytest.raises(VariantsError):
            validate(broken)
