"""A mirror group that names a channel of a layout pattern: the keys reach the plan file, and the assembler
finds the channel's lattice site and the reference channel's arrangement."""

from __future__ import annotations

import json
from typing import Any

import pytest
from hard_boards import MM, Part, build, row
from jsonschema import Draft202012Validator

from copperlint.assembling import pattern_site
from copperlint.intent.assembly import model
from copperlint.intent.assembly.author import SpecError, author
from copperlint.intent.assembly.params import DEFAULT
from copperlint.solver.assemble.body import ChildBody, rigid_poses

from .test_mirror import ACTOR, CH1, SCHEMA, _board, _spec  # pyright: ignore[reportPrivateUsage]

MIRROR = {"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2", "pattern": "adc", "channel": "CH2"}}


def _author(*mirrors: dict[str, Any]) -> dict[str, Any]:
    static, facts, intent = _board()
    spec = _spec(*mirrors, ch1=CH1)
    return author(spec, static, facts, intent, DEFAULT, board_file="b", actor=ACTOR).doc


def test_pattern_and_channel_reach_the_plan() -> None:
    static, _, intent = _board()
    doc = _author(MIRROR)
    plain = _author({"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2"}})
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(json.loads(model.dumps_json(doc)))
    plan = model.load_plan(doc, static, intent)
    got = plan.cluster("ch2")
    assert got is not None and (got.pattern, got.channel) == ("adc", "CH2")
    assert [(c.pattern, c.channel) for c in plan.clusters if c.id != "ch2"] == [(None, None)] * (
        len(plan.clusters) - 1
    )
    assert "pattern:" not in model.dumps(plain)


@pytest.mark.parametrize("keys", [{"pattern": "adc"}, {"channel": "CH2"}, {"pattern": 1, "channel": "CH2"}])
def test_pattern_needs_a_channel(keys: dict[str, Any]) -> None:
    with pytest.raises(SpecError):
        _author({"id": "ch2", "mirror": {"of": "ch1", "sheet": "CH2", **keys}})


# --------------------------------------------------------------------------- the site of a channel

# channel 1 (reference): U at (10, 10), R 3 mm east of it; channel 2: parked anywhere; lattice 8 mm south
STATIC, PLACEMENT, _ = build(
    [
        Part("U1", x=10 * MM, y=10 * MM),
        Part("R1", x=13 * MM, y=10 * MM),
        Part("U2", x=40 * MM, y=30 * MM, rot=90_000),
        Part("R2", x=45 * MM, y=35 * MM),
    ]
)
ROWS = {ref: row(STATIC, ref) for ref in ("U1", "R1", "U2", "R2")}


def _intent(**over: Any) -> dict[str, Any]:
    keys = {ref: STATIC.footprints[r].key for ref, r in ROWS.items()}
    entry: dict[str, Any] = {
        "id": "adc",
        "kind": "array",
        "status": "approved",
        "channels": [{"id": f"CH{k}", "parts": [keys[f"U{k}"], keys[f"R{k}"]]} for k in (1, 2)],
        "lattice": {"pitch_mm": [0, 8]},
    }
    return {"layout_patterns": [{**entry, **over}]}


def _body(*refs: str) -> ChildBody:
    rows = tuple(sorted(ROWS[r] for r in refs))
    lead = ROWS[refs[0]]
    return ChildBody("ch2", lead, rows, {r: (0, 0, 0) for r in rows}, {r: MM for r in rows})


@pytest.mark.parametrize("lead", ["U2", "R2"])
def test_the_body_takes_the_reference_arrangement_at_its_site(lead: str) -> None:
    other = "R2" if lead == "U2" else "U2"
    found = pattern_site(STATIC, PLACEMENT, _intent(), _body(lead, other), "adc", "CH2")
    assert found is not None
    body, frame = found
    poses = rigid_poses(frame, body.rel)
    assert poses[ROWS["U2"]] == (10 * MM, 18 * MM, 0)
    assert poses[ROWS["R2"]] == (13 * MM, 18 * MM, 0)
    assert set(body.radius_nm.values()) == {0}


@pytest.mark.parametrize(
    ("intent", "channel", "refs"),
    [
        (_intent(status="proposed"), "CH2", ("U2", "R2")),
        (_intent(), "CH1", ("U1", "R1")),  # the reference channel itself
        (_intent(), "CH9", ("U2", "R2")),
        (_intent(), "CH2", ("U2", "R1")),  # a part of another channel
        (_intent(lattice=None), "CH2", ("U2", "R2")),
    ],
)
def test_no_site(intent: dict[str, Any], channel: str, refs: tuple[str, str]) -> None:
    assert pattern_site(STATIC, PLACEMENT, intent, _body(*refs), "adc", channel) is None


def test_no_site_while_the_reference_channel_is_not_placed() -> None:
    pending = {ROWS["R1"]}
    assert pattern_site(STATIC, PLACEMENT, _intent(), _body("U2", "R2"), "adc", "CH2", pending) is None
