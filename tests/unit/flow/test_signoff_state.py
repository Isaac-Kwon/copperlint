"""The flow state's sign-off and DRC exclusions."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from copperlint.flow import state
from copperlint.flow.model import Skip

ROOT = Path(__file__).resolve().parents[3]
HASH = "sha256:" + "a" * 64
AT = "2026-12-14T10:00:00Z"
SIGNOFF = state.Signoff(
    "Jane Doe",
    AT,
    HASH,
    HASH,
    {"hard": 0, "soft_cost": 1.5, "allowed": 1, "waived": 0, "unattested": 2, "drc_excluded": 1},
    "ready",
)
EXCLUSION = state.DrcExclusion("DRC-x:1", "clearance", ("U1",), ("uuid-1",), "Jane Doe", AT, "fab accepts it")


def validator() -> Draft202012Validator:
    path = ROOT / "schemas" / "flow-state.schema.json"
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def test_round_trip_and_schema() -> None:
    skips = {"fab": Skip("Jane Doe", AT, "")}
    text = state.dumps(skips, SIGNOFF, [EXCLUSION])
    validator().validate(yaml.safe_load(text))
    assert state.parse_state(text) == state.FlowState(skips, SIGNOFF, (EXCLUSION,))
    assert state.parse(text) == skips
    assert "signoff" not in state.dumps(skips) and "drc_exclusions" not in state.dumps(skips)


def test_a_skip_keeps_the_signoff(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    path = state.state_path(board)
    path.parent.mkdir(parents=True)
    path.write_text(state.dumps({}, SIGNOFF, [EXCLUSION]), encoding="utf-8")
    state.set_skip(board, "fab", by="Jane Doe", at=AT)
    now = state.load_state(board)
    assert (now.signoff, now.drc_exclusions, list(now.skipped)) == (SIGNOFF, (EXCLUSION,), ["fab"])
