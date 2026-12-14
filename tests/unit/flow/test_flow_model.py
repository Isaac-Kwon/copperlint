"""The flow's stages: statuses come from the board and project files, so work can start at any stage."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from copperlint.flow.model import STAGES, AssemblyInputs, EdgeTab, FlowInputs, Skip, evaluate

SCHEMA = json.loads((Path(__file__).resolve().parents[3] / "schemas" / "flow.schema.json").read_text("utf-8"))

DONE = FlowInputs(
    mode="file",
    board_path="b.kicad_pcb",
    intent_path="copperlint/design_intent.yaml",
    footprints=40,
    unlinked=(),
    nets=30,
    outline=True,
    off_board=(),
    fab_profile="jlcpcb_4l_standard",
    key_parts=2,
    missing_docs=(),
    intent_exists=True,
    proposed=0,
    approved=5,
    intent_errors=0,
    hard=0,
    hard_rules={},
    soft_cost=12.5,
    drc_hard=0,
)
SKIP = Skip("A. Designer", "2026-12-08T10:00:00Z", "")


def flow(fi: FlowInputs) -> dict[str, Any]:
    out = evaluate(fi)
    errors = sorted(Draft202012Validator(SCHEMA).iter_errors(out), key=str)
    assert not errors, errors
    return out


def status(out: dict[str, Any]) -> dict[str, str]:
    return {s["id"]: s["status"] for s in out["stages"]}


def stage(out: dict[str, Any], sid: str) -> dict[str, Any]:
    return next(s for s in out["stages"] if s["id"] == sid)


def test_a_placed_and_checked_board_has_nothing_left() -> None:
    out = flow(DONE)
    assert out["current"] is None
    rest = [k for k in status(out) if k not in ("assemble", "signoff")]
    assert {k: status(out)[k] for k in rest} == dict.fromkeys(rest, "done")
    assert status(out)["signoff"] == "optional"
    assert status(out)["assemble"] == "optional"
    assert [s["id"] for s in out["stages"]] == list(STAGES)
    assert "route it in KiCad" in out["next"]


def test_a_board_without_parts_starts_at_the_schematic_update() -> None:
    out = flow(replace(DONE, footprints=0, nets=0, approved=0, intent_exists=False))
    assert out["current"] == "parts"
    assert stage(out, "parts")["actions"][0]["kind"] == "kicad"
    assert status(out)["place"] == "waiting"
    # Nothing on an empty board counts as done just because there is nothing to check yet.
    assert status(out)["datasheets"] == "waiting"
    assert status(out)["edges"] == "waiting"


def test_without_an_outline_the_placer_waits_for_it() -> None:
    out = flow(replace(DONE, outline=False))
    assert out["current"] == "outline"
    assert stage(out, "place")["needs"] == ["outline"]


def test_a_new_board_goes_plan_approve_place_in_order() -> None:
    fi = replace(
        DONE, approved=0, intent_exists=False, off_board=("C1", "U1"), hard=3, hard_rules={"HARD-OUTLINE": 3}
    )
    out = flow(fi)
    s = status(out)
    assert out["current"] == "plan"
    assert (s["plan"], s["approve"], s["place"], s["refine"], s["check"]) == (
        "todo",
        "waiting",
        "todo",
        "waiting",
        "waiting",
    )
    assert "C1, U1" in stage(out, "place")["summary"]


def test_a_plan_imported_from_another_planner_goes_straight_to_approval() -> None:
    out = flow(replace(DONE, approved=0, proposed=7, off_board=("U1",)))
    assert status(out)["plan"] == "done"
    assert out["current"] == "approve"
    assert "7 proposed entries" in stage(out, "approve")["summary"]
    imp = [a for a in stage(out, "plan")["actions"] if a["kind"] == "cli"]
    assert "propose-merge" in imp[0]["command"] and "--from PLAN.yaml" in imp[0]["command"]


def test_intent_errors_come_before_approval() -> None:
    out = flow(replace(DONE, proposed=2, intent_errors=3))
    assert status(out)["approve"] == "todo"
    assert "3 errors" in stage(out, "approve")["summary"]


def test_skipping_the_plan_moves_on_to_placement() -> None:
    fi = replace(DONE, approved=0, intent_exists=False, off_board=("U1",), skipped={"plan": SKIP})
    out = flow(fi)
    s = status(out)
    assert (s["plan"], s["approve"]) == ("skipped", "skipped")
    assert out["current"] == "place"
    assert stage(out, "plan")["skipped"]["by"] == "A. Designer"


def test_a_skip_never_hides_a_stage_that_is_done_or_cannot_be_skipped() -> None:
    out = flow(replace(DONE, off_board=("U1",), skipped={"plan": SKIP, "place": SKIP}))
    s = status(out)
    assert s["plan"] == "done" and "skipped" not in stage(out, "plan")
    assert s["place"] == "todo"


def test_hard_findings_after_placement_are_the_refine_stage() -> None:
    out = flow(replace(DONE, hard=4, hard_rules={"HARD-OVERLAP": 3, "HARD-EDGE-TAB": 1}, drc_hard=None))
    assert out["current"] == "refine"
    assert "HARD-OVERLAP 3, HARD-EDGE-TAB 1" in stage(out, "refine")["summary"]
    assert status(out)["check"] == "waiting"


def test_an_edge_tab_off_the_edge_is_a_part_to_place() -> None:
    tab = EdgeTab("U1801", joined=False, on_edge=False, ends_mm=((104.3, 199.1), (138.6, 199.1)))
    out = flow(replace(DONE, edge_tabs=(tab,), hard=1, hard_rules={"HARD-EDGE-TAB": 1}))
    assert out["current"] == "place"
    assert "U1801" in stage(out, "place")["summary"]
    assert status(out)["edges"] == "waiting"


def test_an_edge_tab_on_the_edge_needs_the_board_edge_cut() -> None:
    tab = EdgeTab("U1801", joined=False, on_edge=True, ends_mm=((104.315, 199.125), (138.615, 199.125)))
    out = flow(replace(DONE, edge_tabs=(tab,)))
    assert out["current"] == "edges"
    text = stage(out, "edges")["actions"][0]["text"]
    assert "(104.315, 199.125)" in text and "(138.615, 199.125)" in text
    assert any("--split-edge-tabs" in a.get("command", "") for a in stage(out, "edges")["actions"])
    joined = flow(replace(DONE, edge_tabs=(replace(tab, joined=True),)))
    assert status(joined)["edges"] == "done"


def test_a_live_session_cuts_edges_in_kicad_and_offers_window_buttons() -> None:
    tab = EdgeTab("J1", joined=False, on_edge=True, ends_mm=((0.0, 0.0), (4.0, 0.0)))
    out = flow(replace(DONE, mode="live", edge_tabs=(tab,), drc_hard=None))
    assert all(a["kind"] != "cli" for a in stage(out, "edges")["actions"])
    assert {a.get("op") for a in stage(out, "check")["actions"]} >= {"drc"}
    assert {a.get("op") for a in stage(out, "place")["actions"]} >= {"place"}
    file_mode = flow(replace(DONE, drc_hard=None))
    assert all(a["kind"] != "ui" for s in file_mode["stages"] for a in s["actions"])


def test_drc_closes_the_flow() -> None:
    assert flow(replace(DONE, drc_hard=None))["current"] == "check"
    out = flow(replace(DONE, drc_hard=2))
    assert out["current"] == "check" and "2 errors" in stage(out, "check")["summary"]


def test_optional_stages_never_become_current() -> None:
    out = flow(replace(DONE, fab_profile=None, missing_docs=("LDL1117S50",)))
    s = status(out)
    assert (s["fab"], s["datasheets"]) == ("optional", "optional")
    assert out["current"] is None


def test_paths_with_spaces_are_quoted_in_commands() -> None:
    out = flow(replace(DONE, board_path="C:/My Boards/example.kicad_pcb", off_board=("U1",)))
    cmd = next(a["command"] for a in stage(out, "place")["actions"] if a["kind"] == "cli")
    assert '"C:/My Boards/example.kicad_pcb"' in cmd


# --------------------------------------------------------------------------- assemble

BIG = replace(DONE, footprints=300, movable=300, off_board=("U1",))


def plan_of(**counts: int) -> AssemblyInputs:
    return AssemblyInputs(
        path="copperlint/assembly.yaml",
        exists=True,
        counts={"todo": 0, "staged": 0, "placed": 0, "skipped": 0, **counts},
    )


def test_the_assemble_stage_sits_between_approve_and_place() -> None:
    ids = [s["id"] for s in flow(DONE)["stages"]]
    assert ids.index("approve") + 1 == ids.index("assemble") == ids.index("place") - 1
    assert "assemble" in [s["id"] for s in flow(DONE)["stages"] if s["skippable"]]


def test_a_small_board_places_directly() -> None:
    out = flow(replace(DONE, movable=79, off_board=("U1",)))
    assert stage(out, "assemble")["status"] == "optional"
    assert out["current"] == "place"
    assert "Small board" in stage(out, "assemble")["summary"]


def test_a_big_board_without_a_plan_needs_one() -> None:
    out = flow(replace(BIG, assembly=AssemblyInputs(path=None, exists=False)))
    st = stage(out, "assemble")
    assert st["status"] == "todo" and out["current"] == "assemble"
    tools = {a.get("tool") for a in st["actions"]}
    assert "propose_assembly" in tools
    assert any(a.get("prompt") == "assemble_board" for a in st["actions"])
    assert replace(BIG, movable=80).assemble_min_parts == 80
    assert stage(flow(replace(BIG, movable=80)), "assemble")["status"] == "todo"


def test_a_plan_in_progress_counts_clusters_and_offers_the_review_once() -> None:
    out = flow(replace(BIG, assembly=plan_of(todo=3, staged=1, placed=6, skipped=2)))
    st = stage(out, "assemble")
    assert st["status"] == "todo" and "8 of 12 clusters" in st["summary"]
    assert any(a["label"] == "Review the plan" for a in st["actions"])
    reviewed = replace(plan_of(todo=3, placed=1), review_effective="reviewed")
    st = stage(flow(replace(BIG, assembly=reviewed)), "assemble")
    assert not any(a["label"] == "Review the plan" for a in st["actions"])
    skipped = replace(plan_of(todo=3, placed=1), review_effective="skipped")
    assert stage(flow(replace(BIG, assembly=skipped)), "assemble")["status"] == "todo"


def test_all_clusters_placed_or_skipped_is_done_and_never_waits_on_the_review() -> None:
    out = flow(replace(BIG, assembly=plan_of(placed=9, skipped=1)))
    assert status(out)["assemble"] == "done"
    assert out["current"] == "place"


def test_the_assemble_stage_waits_for_the_outline_and_can_be_skipped() -> None:
    out = flow(replace(BIG, outline=False))
    assert stage(out, "assemble")["needs"] == ["outline"]
    assert status(out)["assemble"] == "waiting"
    out = flow(replace(BIG, skipped={"assemble": SKIP}))
    assert status(out)["assemble"] == "skipped" and out["current"] == "place"


# ---- start fresh: found_placement ignore -----------------------------------------------------------------


def test_keep_leaves_the_flow_as_it_was() -> None:
    out = flow(DONE)
    assert "found_placement" not in out
    assert replace(DONE, found_placement="keep", unlocked=40) == replace(DONE, unlocked=40)
    assert evaluate(replace(DONE, unlocked=40)) == evaluate(DONE)  # unlocked only counts under ignore


def test_ignore_makes_the_place_stage_todo_and_refine_wait() -> None:
    out = flow(replace(DONE, mode="live", found_placement="ignore", unlocked=38))
    assert out["found_placement"] == "ignore"
    place = stage(out, "place")
    assert place["status"] == "todo"
    assert place["summary"].startswith(
        "Starting fresh: 38 unlocked parts to place (current positions ignored)"
    )
    assert place["details"] == {"found_placement": "ignore", "unlocked": 38}
    assert status(out)["refine"] == "waiting" and stage(out, "refine")["needs"] == ["place"]
    assert out["current"] == "place"
    ui = [a for a in place["actions"] if a["kind"] == "ui"]
    assert ui[0]["op"] == "place" and ui[0]["args"] == {"mode": "scratch"}  # the default action is scratch
    assert {"op": "found_placement", "args": {"mode": "keep"}}.items() <= ui[-1].items()


def test_ignore_without_a_window_offers_no_switch_button() -> None:
    out = flow(replace(DONE, mode="file", found_placement="ignore", unlocked=3))
    assert not [a for a in stage(out, "place")["actions"] if a["kind"] == "ui"]


def test_ignore_with_every_part_locked_has_nothing_to_place() -> None:
    out = flow(replace(DONE, found_placement="ignore", unlocked=0))
    assert stage(out, "place")["status"] == "done"
    assert out["found_placement"] == "ignore"


def test_ignore_counts_the_unlocked_parts_for_the_assemble_stage() -> None:
    placed = replace(DONE, outline=True, off_board=(), movable=0, found_placement="ignore", unlocked=120)
    asm = stage(flow(placed), "assemble")
    assert asm["status"] == "todo" and "120 movable parts" in asm["summary"]
    assert "placement untrusted" in asm["summary"]
    kept = stage(flow(replace(placed, found_placement="keep")), "assemble")
    assert kept["status"] == "optional"  # a placed board is not assembled in steps


def test_ignore_says_it_overrides_a_trusted_plan() -> None:
    plan = AssemblyInputs(path="a.yaml", exists=True, counts={"todo": 3, "placed": 1}, placement="trusted")
    fi = replace(DONE, found_placement="ignore", unlocked=120, assembly=plan)
    assert "overrides the plan's placement (trusted)" in stage(flow(fi), "assemble")["summary"]
    untrusted = replace(plan, placement="untrusted")
    assert "overrides" not in stage(flow(replace(fi, assembly=untrusted)), "assemble")["summary"]
    assert (
        "overrides"
        not in stage(flow(replace(fi, found_placement="keep", assembly=plan)), "assemble")["summary"]
    )
