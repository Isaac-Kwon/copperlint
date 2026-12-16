"""The assembly MCP tools over a real offline board session: valid calls, one bad argument each, the plan
round trip and the hand-off between two MCP sessions."""

from __future__ import annotations

import secrets
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from assembly_support import FAST_PARAMS, stripped_text
from conftest import McpClient

from copperlint.daemon.assembly_store import PlanStore
from copperlint.daemon.board import create_session
from copperlint.daemon.runtime import Config, Paths
from copperlint.daemon.server import DaemonServer
from copperlint.daemon.service import Daemon
from copperlint.intent.assembly import plancheck as pc
from copperlint.intent.assembly import regions as rg
from copperlint.mcp import schemas
from copperlint.mcp.paging import size

BOARD = Path(__file__).resolve().parents[3] / "fixtures" / "boards" / "i2c-moisture-sensor"


def ready_card(c: McpClient, sid: str) -> dict[str, Any]:
    """The current card once its step is prepared: a card slower than the server's short wait (a loaded
    machine) is answered ``preparing`` and is asked for again (bounded at 120 s)."""
    end = time.monotonic() + 120
    card = c.ok("get_assembly", session=sid, kind="card")
    while card.get("status") == "preparing" and time.monotonic() < end:
        time.sleep(0.2)
        card = c.ok("get_assembly", session=sid, kind="card")
    return card


@dataclass
class Ctx:
    server: DaemonServer
    token: str
    c: McpClient
    sid: str
    board: Path


def _make_ctx(tmp_path: Path, config: Config) -> Iterator[Ctx]:
    src = next(BOARD.glob("*.kicad_pcb"))
    board = tmp_path / "board" / "b.kicad_pcb"
    board.parent.mkdir()
    board.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    paths = Paths(tmp_path / "run", tmp_path / "data", tmp_path / "config.toml")
    daemon = Daemon(paths, config, instance_id=secrets.token_hex(4), session_factory=create_session)
    token = secrets.token_urlsafe(32)
    server = DaemonServer(daemon, token)
    thread = server.start_in_thread()
    c = McpClient(server.port, token)
    c.initialize()
    sid = c.ok("open_session", mode="offline", board_path=str(board))["session"]
    try:
        yield Ctx(server, token, c, sid, board)
    finally:
        daemon.request_shutdown()
        thread.join(15)


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[Ctx]:
    yield from _make_ctx(tmp_path, Config())


@pytest.fixture
def small_budget(tmp_path: Path) -> Iterator[Ctx]:
    yield from _make_ctx(tmp_path, Config(mcp_max_steps_per_session=3))


def test_an_auto_run_counts_every_step_against_the_session_budget(small_budget: Ctx) -> None:
    c, sid = small_budget.c, small_budget.sid
    c.ok("propose_assembly", session=sid, start="proposal", ops=[FAST_PARAMS])
    out = c.ok("assembly_step", session=sid, answer="auto", max_steps=500, wait_s=55)
    assert out["auto"]["steps"] == 3  # capped to what the session had left
    c.err("assembly_step", "budget_exhausted", session=sid, answer="auto", max_steps=5)


def test_each_new_tool_works_and_rejects_one_bad_argument(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    c.err("get_assembly", "no_plan", session=sid, kind="summary")
    assert c.ok("get_assembly", session=sid)["blocked"] == "no_plan"
    c.err("get_assembly", "invalid_arguments", session=sid, kind="cluster")
    c.err("get_assembly", "invalid_arguments", session=sid, kind="nope")
    out = c.ok("propose_assembly", session=sid, start="proposal", ops=[FAST_PARAMS])
    assert out["written"] and out["plan_hash_after"].startswith("sha256:")
    c.err("propose_assembly", "forbidden_review", session=sid, ops=[{"op": "review", "state": "reviewed"}])
    c.err("propose_assembly", "invalid_arguments", session=sid)
    card = ready_card(c, sid)
    assert card["status"] == "ready" and len(str(card)) < 3000
    c.err("assembly_step", "invalid_arguments", session=sid, answer="choose", step_id=card["step_id"])
    c.err("assembly_step", "invalid_arguments", session=sid, answer="accept")
    res = c.ok("assembly_step", session=sid, answer="accept", step_id=card["step_id"])
    assert res["result"] == "committed" and res["card"]["step_id"] != card["step_id"]
    c.err("assembly_step", "stale_step", session=sid, answer="accept", step_id=card["step_id"])
    plan = c.ok("get_assembly", session=sid, kind="plan")
    assert plan["page"]["total"] == len(plan["clusters"]) > 0 and plan["counts"]["staged"] == 1
    cl = c.ok(
        "get_assembly",
        session=sid,
        kind="cluster",
        cluster=next(r["id"] for r in plan["clusters"] if r["own"]),
    )
    assert cl["members"]
    assert c.ok("get_assembly", session=sid, kind="proposal")["draft_hash"].startswith("sha256:")


def test_201_ops_are_refused_200_dry_run_in_one_call_and_reviewed_is_not_in_the_schema(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    c.err(
        "propose_assembly",
        "invalid_arguments",
        session=sid,
        ops=[{"op": "params", "params": {"seed": 3}}] * 201,
    )
    c.ok("propose_assembly", session=sid, start="proposal", ops=[FAST_PARAMS])
    ops = [{"op": "params", "params": {"seed": i}} for i in range(200)]
    out = c.ok("propose_assembly", session=sid, ops=ops, dry_run=True)
    assert not out["written"] and out["results_omitted"] + len(out["results"]) == 200  # in the size budget
    op = schemas.BY_NAME["propose_assembly"].input["properties"]["ops"]["items"]
    assert "review" in op["properties"]["op"]["enum"] and "merge_into" in op["properties"]["op"]["enum"]
    assert op["properties"]["state"] == {"const": "skipped"}
    err = c.err(
        "propose_assembly", "forbidden_review", session=sid, ops=[{"op": "review", "state": "reviewed"}]
    )
    assert "a person sets reviewed in the window" in err["message"]


def _leaf(c: McpClient, sid: str) -> tuple[str, list[dict[str, Any]], str]:
    """A leaf with at least two members, its member rows and a block to move one into."""
    rows: list[dict[str, Any]] = []
    cursor = None
    while True:
        page = c.ok("get_assembly", session=sid, kind="plan", **({"cursor": cursor} if cursor else {}))
        rows += page["clusters"]
        cursor = page["page"]["next_cursor"]
        if not cursor:
            break
    parents = {r["parent"] for r in rows}
    leaf = next(r for r in rows if r["id"] not in parents and r["own"] >= 2)
    other = next(r["id"] for r in rows if r["id"] != leaf["id"])
    members = c.ok("get_assembly", session=sid, kind="cluster", cluster=leaf["id"])["members"]
    return leaf["id"], members, other


def test_a_failed_batch_has_the_shape_of_a_successful_one(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    first = c.ok("propose_assembly", session=sid, start="proposal", ops=[FAST_PARAMS])
    leaf, _, _ = _leaf(c, sid)
    ops = [{"op": "set", "cluster": leaf, "fields": {"order": 7}}, {"op": "remove", "cluster": "nope"}]
    out, is_error = c.call("propose_assembly", session=sid, ops=ops, dry_run=True)
    assert is_error and out["error"]["code"] == "unknown_cluster"
    assert (
        out["written"] is False
        and out["plan_hash_after"] == out["plan_hash_before"] == first["plan_hash_after"]
    )
    assert [r["ok"] for r in out["results"]] == [True, False]
    assert out["results"][1]["error"]["code"] == "unknown_cluster" and "details" not in out["error"]
    assert out["doc_hash_before"] == out["doc_hash_after"] == first["doc_hash_after"]


def test_expected_doc_hash_guards_labels_and_provenance_shows(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    first = c.ok("propose_assembly", session=sid, start="proposal", ops=[FAST_PARAMS])
    summary = c.ok("get_assembly", session=sid, kind="summary")
    assert summary["doc_hash"] == first["doc_hash_after"] and isinstance(summary["single_part_leaves"], list)
    leaf, members, other = _leaf(c, sid)
    seed_ref = members[0]["ref"]
    moved = next(m["ref"] for m in members if m["ref"] != seed_ref)
    note = c.ok(
        "propose_assembly", session=sid, ops=[{"op": "set", "cluster": other, "fields": {"note": "checked"}}],
        expected_doc_hash=first["doc_hash_after"],
    )  # fmt: skip
    assert note["written"] and note["plan_hash_after"] == first["plan_hash_after"]
    assert note["doc_hash_after"] != first["doc_hash_after"]
    # a client that read before the note edit: the plan hash still matches, the doc hash does not
    ops = [{"op": "set", "cluster": other, "fields": {"note": "mine"}}]
    dry = c.ok(
        "propose_assembly", session=sid, ops=ops, expected_plan_hash=first["plan_hash_after"], dry_run=True
    )
    assert not dry["written"] and dry["doc_hash_before"] == note["doc_hash_after"]
    assert dry["doc_hash_after"] not in (None, dry["doc_hash_before"])  # what the edit would give
    stale = c.err(
        "propose_assembly", "stale_plan", session=sid, ops=ops, expected_doc_hash=first["doc_hash_after"]
    )
    assert stale["details"]["current_doc_hash"] == note["doc_hash_after"]
    out = c.ok(
        "propose_assembly", session=sid, expected_doc_hash=note["doc_hash_after"],
        ops=[{"op": "move_members", "members": [moved], "to": other, "reason": "closer to its load"}],
    )  # fmt: skip
    assert out["written"]
    view = c.ok("get_assembly", session=sid, kind="cluster", cluster=other)
    assert view["cluster"]["origin"] == "planner"
    assert view["cluster"]["edited_by"].startswith("agent:t-")  # clientInfo.name of the test client is "t"
    assert next(m for m in view["members"] if m["ref"] == moved)["reason"] == "closer to its load"
    # a new proposal over this plan: the plan hash alone does not cover the notes and the review
    c.err(
        "propose_assembly", "stale_plan", session=sid, start="proposal", replace=True,
        expected_plan_hash=out["plan_hash_after"],
    )  # fmt: skip
    dry = c.ok(
        "propose_assembly", session=sid, start="proposal", replace=True, dry_run=True,
        expected_doc_hash=out["doc_hash_after"],
    )  # fmt: skip
    again = c.ok(
        "propose_assembly", session=sid, start="proposal", replace=True,
        expected_doc_hash=out["doc_hash_after"],
    )  # fmt: skip
    assert again["written"] and not dry["written"] and dry["doc_hash_after"] == again["doc_hash_after"]
    summary = c.ok("get_assembly", session=sid, kind="summary")
    assert summary["doc_hash"] == again["doc_hash_after"]


def test_a_second_mcp_session_runs_the_plan_to_the_end(ctx: Ctx) -> None:
    ctx.c.ok("propose_assembly", session=ctx.sid, start="proposal", ops=[FAST_PARAMS])
    second = McpClient(ctx.server.port, ctx.token)
    second.initialize()
    card = ready_card(second, ctx.sid)
    assert card["step_id"].startswith("st:")
    out: dict[str, Any] = second.ok("assembly_step", session=ctx.sid, answer="auto", max_steps=500, wait_s=10)
    for _ in range(60):
        if out["result"] != "running":
            break
        job = second.ok("get_job", session=ctx.sid, job=out["job"])
        if job["status"] != "running":
            break
        import time

        time.sleep(2)
    done = second.ok("get_assembly", session=ctx.sid, kind="summary")
    assert done["current"] is None and done["counts"]["todo"] == 0


def test_run_placer_scope_input_is_checked(ctx: Ctx) -> None:
    ctx.c.err("run_placer", "invalid_arguments", session=ctx.sid, mode="improve", scope={"refs": []})
    ctx.c.err("run_placer", "no_plan", session=ctx.sid, mode="improve", scope={"cluster": "cl-1"})


def _board_refs(board: Path) -> list[str]:
    import re

    refs = re.findall(r'\(property "Reference" "([^"]+)"', board.read_text(encoding="utf-8"))
    return sorted(r for r in set(refs) if refs.count(r) == 1 and "*" not in r)


def test_a_planner_authors_the_whole_plan_in_one_call(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    refs = _board_refs(ctx.board)
    assert "IC1" in refs and "C1" in refs
    rest = [r for r in refs if r not in ("IC1", "C1", "C2", "P1", "P2")]
    spec = (
        "order: [mcu, io]\n"
        "groups:\n"
        "  - id: mcu\n    label: sensor MCU\n    kind: block\n    domain: digital\n"
        f"    members: [{', '.join(rest[:-1])}]\n"
        "    children:\n"
        "      - {id: ic1, seed: IC1, label: MCU and decaps,\n"
        "         members: [IC1, {ref: C1, reason: VDD decap}, C2]}\n"
        "  - {id: io, kind: connector, leaf: true, members: [P1, P2]}\n"
        f"unassigned_ok: [{{ref: {rest[-1]}, reason: test}}]\n"
    )
    dry = c.ok("propose_assembly", session=sid, start="planner", plan=spec, dry_run=True)
    assert (
        dry["written"] is False
        and dry["plan_hash_before"] is None
        and dry["plan_hash_after"].startswith("sha256:")
    )
    assert dry["unassigned"] == {"count": 2, "refs": ["G***", "G***"], "accepted": 1}  # two logos
    assert dry["diff"]["added"] == ["ic1", "io", "mcu"] and dry["filled"]["leaves"] == 0
    rep = dry["report"]  # the MCU's support parts join ic1, each with its tie
    assert rep["view"] == "compact" and rep["summary"]["parts"] == dry["filled"]["parts"] > 0
    assert [(lf["leaf"], lf["seed"]) for lf in rep["leaves"]] == [("ic1", "IC1")]
    assert len(rep["leaves"][0]["add"]) == dry["filled"]["parts"] and dry["page"]["next_cursor"] is None
    full = c.ok("propose_assembly", session=sid, start="planner", plan=spec, dry_run=True, report="full")
    assert {a["ref"] for a in full["report"]["leaves"][0]["add"]} == {
        x.split()[0] for x in rep["leaves"][0]["add"]
    }
    out = c.ok("propose_assembly", session=sid, start="planner", plan=spec)
    assert out["report"]["summary"] == rep["summary"]  # a write reports the same fill
    assert out["written"] and out["plan_hash_after"] == dry["plan_hash_after"]
    assert dry["doc_hash_after"] == out["doc_hash_after"]  # a dry run says the hash it would write
    assert out["unassigned"] == dry["unassigned"] and out["filled"] == dry["filled"]
    assert c.ok("get_assembly", session=sid, kind="summary")["doc_hash"] == out["doc_hash_after"]
    view = c.ok("get_assembly", session=sid, kind="cluster", cluster="ic1")
    assert view["cluster"]["origin"] == "planner" and view["cluster"]["label"] == "MCU and decaps"
    assert next(m for m in view["members"] if m["ref"] == "C1")["reason"] == "VDD decap"
    assert ready_card(c, sid)["status"] == "ready"
    # replacing a plan: replace with the doc hash the client last saw
    c.err("propose_assembly", "plan_exists", session=sid, start="planner", plan=spec)
    c.err("propose_assembly", "stale_plan", session=sid, start="planner", plan=spec, replace=True)
    c.err(
        "propose_assembly", "stale_plan", session=sid, start="planner", plan=spec, replace=True,
        expected_plan_hash=out["plan_hash_after"],
    )  # fmt: skip
    c.err(
        "propose_assembly", "stale_plan", session=sid, start="planner", plan=spec, replace=True,
        expected_doc_hash=dry["plan_hash_after"],
    )  # fmt: skip
    again = c.ok(
        "propose_assembly", session=sid, start="planner", plan=spec, replace=True,
        expected_doc_hash=out["doc_hash_after"],
    )  # fmt: skip
    assert again["written"] and again["plan_hash_after"] == out["plan_hash_after"]


def test_a_bad_spec_lists_its_problems(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    spec = {"groups": [{"id": "a", "members": ["IC1", "NOPE"]}, {"id": "b", "members": ["IC1"], "colour": 1}]}
    err = c.err("propose_assembly", "invalid_plan", session=sid, start="planner", plan=spec)
    paths = {e["path"] for e in err["details"]["errors"]}
    assert {"groups[0].members[1]", "groups[1].members[0]", "groups[1].colour"} <= paths
    assert err["details"]["count"] == len(err["details"]["errors"]) == 3 and err["details"]["more"] == 0
    assert err["message"].startswith("3 problem(s) in the plan spec (3 shown); first ")
    many = {"groups": [{"id": "a", "members": [f"NOPE{i}" for i in range(200)]}]}
    err = c.err("propose_assembly", "invalid_plan", session=sid, start="planner", plan=many)
    d = err["details"]
    assert d["stopped"] and d["more"] == d["count"] - len(d["errors"]) > 0
    assert f"{len(d['errors'])} shown, {d['more']} more; the check stopped there" in err["message"]
    c.err("propose_assembly", "invalid_arguments", session=sid, start="planner")
    c.err("get_assembly", "no_plan", session=sid, kind="summary")  # nothing was written


def test_region_forms_are_written_as_polygons_on_the_board_outline(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    box = c.ok("get_netgraph", session=sid, view="summary")["head"]["board"]["box_mm"]
    spec = {
        "regions": [{"id": "tl", "corner": "top_left", "width_mm": 10, "depth_mm": 5}],
        "groups": [{"id": "mcu", "region": "tl", "members": ["IC1"]}],
    }
    out = c.ok("propose_assembly", session=sid, start="planner", plan=spec, dry_run=True, fill="graph")
    assert out["report"]["summary"]["fill"] == "graph"
    for width in (1e9, 10**400):  # JSON carries an int too large for a float
        huge = {**spec, "regions": [{**spec["regions"][0], "width_mm": width}]}
        err = c.err("propose_assembly", "invalid_plan", session=sid, start="planner", plan=huge)
        assert err["details"]["errors"][0]["path"] == "regions[0].width_mm"
        head = c.ok("get_netgraph", session=sid, view="check", plan=huge)["head"]
        assert head["spec_errors"][0]["path"] == "regions[0].width_mm"
    out = c.ok("propose_assembly", session=sid, start="planner", plan=spec)
    doc = PlanStore(Path(out["plan_path"])).read()
    assert out["written"] and doc is not None
    x0, y0 = box[0], box[1]
    x1, y1 = round(x0 + 10, 6), round(y0 + 5, 6)
    assert doc["regions"] == [
        {"id": "tl", "domain": None, "polygon_mm": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]}
    ]


def test_a_check_of_a_plan_with_every_region_it_may_hold_fits_a_page(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    refs = [x["data"]["ref"] for x in c.ok("get_facts", session=sid, kinds=["components"])["items"]]
    tag = "x" * 40
    spec = {
        "regions": [
            {"id": f"r{tag}{i:03d}", "corner": "NW", "width_mm": 1, "depth_mm": 1}
            for i in range(rg.MAX_REGIONS)
        ],
        "groups": [
            {"id": f"g{tag}{i:03d}", "region": f"r{tag}{i % rg.MAX_REGIONS:03d}", "members": [ref]}
            for i, ref in enumerate(r for r in refs if refs.count(r) == 1)
        ],
    }
    for rows in ("none", "flagged", "all"):
        head = c.ok("get_netgraph", session=sid, view="check", plan=spec, rows=rows)["head"]
        kept = head["regions"]
        assert kept and len(kept) + head["regions_more"] == rg.MAX_REGIONS
        assert all(len(r["groups"]) <= pc.REGION_GROUPS_CUT + 1 for r in kept)


def test_a_cursor_alone_reads_on_and_never_writes(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    c.err("propose_assembly", "cursor_invalid", session=sid, cursor="bm9wZQ")
    c.err("get_assembly", "no_plan", session=sid, kind="summary")  # nothing was written


def test_tree_and_empty_start_with_a_persons_group(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    tree = c.ok("get_assembly", session=sid, kind="tree")
    assert tree["plan_hash"] is None and size(tree) <= 6000
    refs = _board_refs(ctx.board)
    assert tree["counts"]["parts"] == tree["counts"]["loose"] == tree["page"]["total"]
    assert c.ok("propose_assembly", session=sid, start="empty")["written"]
    assert c.ok("get_assembly", session=sid).get("blocked") != "no_plan"
    c.err("propose_assembly", "plan_exists", session=sid, start="empty")

    window = ctx.server.daemon.get_session(sid)
    ops = [{"op": "add", "id": "g-mine", "kind": "block", "members": refs[:2]}]
    out = window.propose_assembly({"ops": ops, "auto_seed": True, "check": True, "view": "tree"}, "human:ui")
    assert out["tree"]["rows"][0]["origin"] == "person" and "warnings" in out["check"]
    move = [{"op": "move_members", "members": refs[2:3], "to": "g-mine"}]
    c.err("propose_assembly", "person_cluster", session=sid, ops=move)
    assert c.ok("propose_assembly", session=sid, ops=move, override_person=True, check=True)["written"]


def test_sheet_start_and_one_bad_value_for_each_new_input(ctx: Ctx) -> None:
    c, sid = ctx.c, ctx.sid
    assert c.ok("propose_assembly", session=sid, start="sheets", check=True)["written"]
    c.err("propose_assembly", "invalid_arguments", session=sid, start="nope")
    for name in ("override_person", "auto_seed", "check"):
        c.err("propose_assembly", "invalid_arguments", session=sid, start="empty", **{name: "yes"})
    bad = {"op": "set_unassigned", "members": ["X1"], "ok": "yes"}
    c.err("propose_assembly", "invalid_arguments", session=sid, ops=[bad])
