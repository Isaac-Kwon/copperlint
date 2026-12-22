"""``get_placement_map``: placer profile only, a small tool definition, a result under the budget whose rows
decode back to the engine body, trimming order, and a plain ``locked`` error."""

from __future__ import annotations

import json
from typing import Any

from conftest import Env
from mcp_fakes import small_map_body

from copperlint.mcp import schemas
from copperlint.mcp.paging import BUDGET, size

TOOL = "get_placement_map"


def test_the_tool_is_in_placer_and_all_only() -> None:
    assert TOOL in schemas.profile_tools("placer") and TOOL in schemas.profile_tools("all")
    for p in ("planner", "assembly"):
        assert TOOL not in schemas.profile_tools(p)
    t = schemas.BY_NAME[TOOL]
    assert not t.writes and t.idempotent


def test_the_tool_definition_is_at_most_1200_bytes() -> None:
    entry = next(t for t in schemas.tool_list() if t["name"] == TOOL)
    assert len(json.dumps(entry, separators=(",", ":"))) <= 1_200
    assert len(schemas.BY_NAME[TOOL].description) <= 300


def test_rows_decode_to_the_engine_cells(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    out = c.ok(TOOL, ref="U1")
    body = small_map_body("U1")
    # cell 0 predicted colour 6, cell 1 exact colour 1 ('b'), cell 2 HARD up predicted ('x'),
    # cell 3 exact colour 5 ('f'), cell 4 off, cell 5 not computed
    assert out["rows"] == ["6bx", "f ."]
    assert out["here"] == [1, 0] and out["nx"] == 3 and out["ny"] == 2
    assert out["first_mm"] == [11.0, 20.0] and out["pitch_mm"] == 0.5
    assert out["pose"] == {"x_mm": 11.0, "y_mm": 20.5, "rot_deg": 90, "side": "top"}
    assert out["counts"] == {"exact": 2, "predicted": 2, "hard": 1, "none": 1, "off": 1}
    assert out["not_repriced"] == ["ROUTE-X"] and body["ref"] == "U1"
    assert out["best"][0]["exact"] is True and out["best"][0]["why"] == [["PROX-DECAP", -0.002]]
    assert size(out) <= BUDGET


def test_request_is_translated_and_capped(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    c.ok(TOOL, ref="U1", rot_deg=90, pitch_mm=0.25, radius_mm=10, exact_cells=3, best=2)
    args, actor = env.board.map_calls[-1]
    assert args == {
        "ref": "U1", "rot_mdeg": 90_000, "pitch_nm": 250_000, "radius_nm": 10_000_000,
        "exact_cells": 3, "max_cells": 1_681,
    }  # fmt: skip
    assert actor.startswith("agent:")


def test_the_largest_map_fits_the_budget_and_trims_why_first(env: Env) -> None:
    n = 41
    body: dict[str, Any] = small_map_body("U1")
    body.update(
        nx=n, ny=n, state=[3] * (n * n), dc=[0] * (n * n), dm=[0] * (n * n), ds=[-1_000] * (n * n),
        dh=[0] * (n * n), colour=[1] * (n * n), here=None,
        exact=[{"cell": k, "why": [["PROX-DECAP-LONGER-RULE-NAME", -1_000]] * 40} for k in range(16)],
    )  # fmt: skip
    c = env.client()
    env.open_board(c)  # the fake board exists once a session is open
    env.board.map_body = body
    out = c.ok(TOOL, ref="U1", best=10)
    assert size(out) <= BUDGET
    assert len(out["rows"]) == n and all(len(r) == n for r in out["rows"])
    # 41 x 41 rows and ten best cells fit; their reasons do not, so they go first and every best cell stays
    assert out["trimmed"] == ["why"] and len(out["best"]) == 10
    assert not any("why" in b for b in out["best"])


def test_a_locked_part_gives_a_plain_error(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    c.err(TOOL, "locked", ref="LOCKED")


def test_bad_arguments_are_refused(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    c.err(TOOL, "invalid_arguments", ref="U1", pitch_mm=0.3)
    c.err(TOOL, "invalid_arguments", ref="U1", radius_mm=26)
