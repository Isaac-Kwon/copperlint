"""``plan_hash`` covers the plan part only (AS-2)."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from copperlint.intent.assembly import model

from .test_model import KEY, example


def _hash(doc: dict[str, Any]) -> str:
    return model.plan_hash(doc)


text = st.text(alphabet="abcdef XYZ-_", max_size=20)


@settings(max_examples=60, deadline=None)
@given(
    status=st.sampled_from(model.STATUSES),
    origin=st.sampled_from(model.ORIGINS),
    label=text,
    note=text,
    ref=text,
    tie=text,
    state=st.sampled_from(model.REVIEW_STATES),
    by=st.none() | text,
    progress=st.dictionaries(text, st.integers(), max_size=3),
    shash=st.sampled_from(["sha256:" + "0" * 64, "sha256:" + "1" * 64]),
)
def test_excluded_fields_do_not_change_the_hash(**kw: Any) -> None:
    doc = example()
    before = _hash(doc)
    d = copy.deepcopy(doc)
    for c in d["clusters"]:
        c["status"], c["origin"], c["label"], c["note"] = kw["status"], kw["origin"], kw["label"], kw["note"]
        for m in c["members"]:
            m["ref"], m["tie"], m["via"] = kw["ref"], kw["tie"], kw["tie"]
        if c.get("seed"):
            c["seed"]["ref"] = kw["ref"]
    d["review"] = {"state": kw["state"], "by": kw["by"], "at": None, "plan_hash": "sha256:" + "2" * 64}
    d["progress"] = {"seed": 1, "bodies": kw["progress"]}
    d["changed"] = {"by": kw["by"] or "x", "at": None, "tool": "t"}
    d["board"]["static_hash"] = kw["shash"]
    d["intent_hash"] = kw["shash"]
    d["plan_hash"] = "sha256:" + "3" * 64
    assert _hash(d) == before


def _mutations() -> list[tuple[str, Any]]:
    def m(path: list[Any], value: Any) -> tuple[str, Any]:
        return (".".join(map(str, path)), (path, value))

    return [
        m(["board", "file"], "other.kicad_pcb"),
        m(["params", "slack_mm"], 2.0),
        m(["params", "split", "start_parts"], 11),
        m(["params", "seed"], 2),
        m(["clusters", 2, "order"], 5),
        m(["clusters", 2, "kind"], "digital"),
        m(["clusters", 2, "domain"], "mixed"),
        m(["clusters", 2, "region"], "edge-n"),
        m(["clusters", 2, "slack_mm"], 3.0),
        m(["clusters", 2, "member_slack_mm"], {KEY + "41": 4.0}),
        m(["clusters", 2, "parent"], None),
        m(["clusters", 2, "id"], "cl-renamed"),
        m(["clusters", 2, "members"], [{"id": KEY + "40"}, {"id": KEY + "41"}]),
        m(["clusters", 2, "seed"], {"id": KEY + "41"}),
        m(["regions", 0, "polygon_mm"], [[10, 10], [60, 10], [60, 51]]),
        m(["regions", 1, "edge_band", "depth_mm"], 9),
        m(["regions", 0, "domain"], "digital"),
    ]


def test_every_hashed_field_changes_the_hash() -> None:
    base = example()
    seen = {_hash(base)}
    for name, (path, value) in _mutations():
        d = copy.deepcopy(base)
        node: Any = d
        for k in path[:-1]:
            node = node[k]
        node[path[-1]] = value
        if name.startswith("clusters.2.id"):
            for c in d["clusters"]:
                if c.get("parent") == "cl-3f9a0c2d1e":
                    c["parent"] = value
        h = _hash(d)
        assert h not in seen, name
        seen.add(h)


def test_member_and_cluster_order_in_the_file_do_not_matter() -> None:
    d = example()
    swapped = copy.deepcopy(d)
    swapped["clusters"].reverse()
    for c in swapped["clusters"]:
        c["members"].reverse()
    swapped["regions"].reverse()
    assert _hash(swapped) == _hash(d)


def test_yaml_and_json_give_the_same_hash() -> None:
    d = example()
    from_yaml = model.loads(model.dumps(d))
    from_json = model.loads(model.dumps_json(d), is_json=True)
    assert _hash(from_yaml) == _hash(from_json) == _hash(d)


def test_hash_is_pinned() -> None:
    """Fixed digest of the example: a change means the canonical form changed."""
    assert _hash(example()) == example()["plan_hash"]


def test_the_placement_option_is_written_and_hashed_only_when_untrusted() -> None:
    from copperlint.intent.assembly.params import DEFAULT, ParamError, from_doc

    assert "placement" not in DEFAULT.to_doc() and "placement" not in DEFAULT.hash_form()
    p = from_doc({"placement": "untrusted"})
    assert p.placement == "untrusted"
    assert p.to_doc()["placement"] == "untrusted" and p.hash_form()["placement"] == "untrusted"
    assert from_doc(p.to_doc()) == p
    assert from_doc({"placement": "trusted"}) == DEFAULT
    with pytest.raises(ParamError):
        from_doc({"placement": "random"})


def test_the_work_budgets_are_written_and_hashed_only_when_changed() -> None:
    from copperlint.intent.assembly.params import DEFAULT, ParamError, from_doc

    # a plan written before the work budgets existed keeps its bytes and its hash
    assert "work" not in DEFAULT.to_doc() and "work" not in DEFAULT.hash_form()
    assert _hash(example()) == example()["plan_hash"]
    p = from_doc({"work": {"fill_budget": 5000, "part_budget": 0}})
    assert (p.work_fill_budget, p.work_refine_budget, p.work_part_budget) == (5000, 1_000_000, 0)
    assert p.to_doc()["work"] == {"fill_budget": 5000, "refine_budget": 1_000_000, "part_budget": 0}
    assert p.hash_form()["work"] == [5000, 1_000_000, 0] and from_doc(p.to_doc()) == p
    assert from_doc({"work": {"fill_budget": 400_000}}) == DEFAULT
    assert p.work_budget(p.work_fill_budget, 10) == 5000
    assert DEFAULT.work_budget(DEFAULT.work_fill_budget, 800) == 3_200_000  # 4000 per part
    for bad in ({"fill_budget": 0}, {"refine_budget": 1.5}, {"part_budget": -1}, {"time_cap_s": 10}):
        with pytest.raises(ParamError):
            from_doc({"work": bad})


def test_the_stage_time_cap_is_a_safety_stop_and_old_values_are_kept() -> None:
    from copperlint.intent.assembly.params import DEFAULT, from_doc

    assert DEFAULT.split_stage_time_cap_ms == 3_600_000  # a safety stop: the work budgets end a step first
    assert DEFAULT.stage_cap_ms == 3_600_000 and not DEFAULT.old_stage_cap
    old = from_doc({"split": {"stage_time_cap_s": 30.0}})  # what plan files written before carry
    assert old.split_stage_time_cap_ms == 30_000 and old.to_doc()["split"]["stage_time_cap_s"] == 30.0


def test_the_old_default_stage_cap_is_read_as_the_safety_stop_and_keeps_bytes_and_hash() -> None:
    from copperlint.intent.assembly.params import from_doc

    # every plan written before the work budgets carries 30 s and no work group: the old default, not a choice
    old = from_doc({"split": {"stage_time_cap_s": 30.0}})
    assert old.old_stage_cap and old.stage_cap_ms == 3_600_000
    assert "work" not in old.to_doc() and from_doc(old.to_doc()) == old  # the file keeps its bytes
    doc = example()
    doc["params"] = {"split": {"stage_time_cap_s": 30.0}}
    before = "sha256:0abf53acce8c1146447bcb01166b5032567a16d37656d40036a3d49efd7e7389"  # its hash before
    assert _hash(doc) == before
    # 30 s on purpose: with the work group (kept by the file then, at its defaults too) or another value
    meant = from_doc({"split": {"stage_time_cap_s": 30.0}, "work": {}})
    assert not meant.old_stage_cap and meant.stage_cap_ms == 30_000
    assert meant.to_doc()["work"] == {"fill_budget": 400_000, "refine_budget": 1_000_000, "part_budget": 4000}
    assert from_doc(meant.to_doc()) == meant
    doc["params"] = {"split": {"stage_time_cap_s": 30.0}, "work": {}}
    assert _hash(doc) != before
    assert from_doc({"split": {"stage_time_cap_s": 31}}).stage_cap_ms == 31_000
    assert from_doc({"split": {"stage_time_cap_s": 10}}).stage_cap_ms == 10_000
