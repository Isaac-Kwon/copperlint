"""The compact read views of the agent tools over the real offline board session: facts rows, pins of a part
and parts of a net, plan rows with members and sheet names, cluster pages, schematic ties, flow trimming."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from golden_slices import committed_boards
from test_planner_tools import Ctx, fixed_clock, make_ctx  # noqa: F401  (fixed_clock is an autouse fixture)

from copperlint.daemon import readviews
from copperlint.mcp import tools
from copperlint.mcp.paging import BUDGET, size


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[Ctx]:
    yield from make_ctx(tmp_path, committed_boards()["n0183to2k"].read_text(encoding="utf-8"))


def pages(x: Ctx, tool: str, key: str, **kw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cursor = None
    while True:
        args = {"cursor": cursor} if cursor else dict(kw)
        r = x.c.ok(tool, session=x.sid, **args)
        assert size(r) <= BUDGET
        out += r[key]
        cursor = r["page"]["next_cursor"]
        if not cursor:
            return out


def test_facts_rows_are_compact_and_filterable(ctx: Ctx) -> None:
    comps = pages(ctx, "get_facts", "items", kinds=["components"])
    assert comps and all(i["kind"] == "components" for i in comps)
    row = comps[0]["data"]
    assert row["ref"] and "id" not in row and "fp_uuid" not in row and "sid" in row
    full = pages(ctx, "get_facts", "items", kinds=["components"], full=True)
    assert "id" in full[0]["data"] and len(full) == len(comps)
    first = ctx.c.ok("get_facts", session=ctx.sid, kinds=["components"])
    assert first["page"]["returned"] > 14
    caps = pages(ctx, "get_facts", "items", kinds=["decap_candidates"])
    assert all("truncated" not in i["data"] for i in caps)
    assert all(isinstance(p, str) for i in caps for p in i["data"]["pins"])


def test_facts_sheets_and_serves_basis(ctx: Ctx) -> None:
    sheets = pages(ctx, "get_facts", "items", kinds=["sheets"])
    assert sheets and {"id", "name", "parts"} <= set(sheets[0]["data"])
    assert sum(s["data"]["parts"] for s in sheets) == len(
        pages(ctx, "get_facts", "items", kinds=["components"])
    )
    serves = pages(ctx, "get_facts", "items", kinds=["decap_serves"])
    assert all(i["data"]["basis"] == "placement" for i in serves)


def test_pins_of_a_part_and_parts_of_a_net(ctx: Ctx) -> None:
    comps = pages(ctx, "get_facts", "items", kinds=["components"])
    ic = next(i["data"]["ref"] for i in comps if i["data"].get("role") == "ic")
    out = ctx.c.ok("get_pins", session=ctx.sid, ref=ic)
    assert out["part"]["ref"] == ic and out["pins"] and {"pad", "net"} <= set(out["pins"][0])
    net = next(p["net"] for p in out["pins"] if p["net"])
    on = pages(ctx, "get_pins", "pins", net=net)
    assert any(p["ref"] == ic for p in on)
    ctx.c.err("get_pins", "invalid_arguments", session=ctx.sid)
    ctx.c.err("get_pins", "invalid_arguments", session=ctx.sid, net="NO-SUCH-NET")
    ctx.c.err("get_pins", "unknown_component", session=ctx.sid, ref="Z999")


def test_parts_full_refs(ctx: Ctx) -> None:
    short = pages(ctx, "get_planner_context", "items", kind="parts", all_parts=True)
    full = pages(ctx, "get_planner_context", "items", kind="parts", all_parts=True, full_refs=True)
    assert [r["n_refs"] for r in short] == [r["n_refs"] for r in full]
    assert all(len(r["refs"]) == min(r["n_refs"], 300) for r in full)
    assert any(r["n_refs"] > 12 for r in full) <= any(len(r["refs"]) > 12 for r in full)


def test_assembly_rows_members_pages_and_ties(ctx: Ctx) -> None:
    ctx.c.ok("propose_assembly", session=ctx.sid, start="proposal")
    plan = pages(ctx, "get_assembly", "clusters", kind="plan")
    prop = pages(ctx, "get_assembly", "clusters", kind="proposal")
    assert plan and all("label" in r and r["members"] for r in plan)
    assert [r["id"] for r in plan] == [r["id"] for r in prop]
    assert all(len(r["members"]) <= readviews.MEMBER_REFS for r in plan)
    assert all(len(r["members"]) + r.get("members_more", 0) == r["own"] for r in plan)
    biggest = max(plan, key=lambda r: r["own"])
    rows = pages(ctx, "get_assembly", "members", kind="cluster", cluster=biggest["id"])
    assert len(rows) == biggest["own"] and "id" not in rows[0] and rows[0]["sid"]
    with_ids = pages(ctx, "get_assembly", "members", kind="cluster", cluster=biggest["id"], ids=True)
    assert all(m["id"].startswith("/") or m["id"].startswith("fp:") for m in with_ids)
    ties = pages(ctx, "get_assembly", "ties", kind="ties")
    assert all({"sat", "seed", "rule", "via"} <= set(t) for t in ties)
    assert ctx.c.ok("get_assembly", session=ctx.sid, kind="ties")["basis"] == "schematic"


def test_flow_is_trimmed_not_failed() -> None:
    def stage(i: int, status: str, current: bool = False) -> dict[str, Any]:
        acts = [{"kind": "cli", "label": f"do {i}", "text": "x" * 400, "command": "c"} for _ in range(3)]
        return {"id": f"s{i}", "status": status, "summary": "y" * 100, "skippable": False, "actions": acts}

    out: dict[str, Any] = {
        "current": "s5",
        "stages": [stage(i, "done" if i < 4 else "todo") for i in range(1, 9)],
    }
    assert size(out) > BUDGET
    tools._trim_flow(out)  # pyright: ignore[reportPrivateUsage]
    assert size(out) <= BUDGET
    cur = next(s for s in out["stages"] if s["id"] == "s5")
    assert len(cur["actions"]) == 3 and "text" in cur["actions"][0]
    assert "s5" not in out["trimmed"] and "s1" in out["trimmed"]
    assert json.dumps(out)


def test_board_digest(ctx: Ctx) -> None:
    first = ctx.c.ok("get_board_digest", session=ctx.sid)
    assert first["sheets"] and first["parts"][0]["ref"]
    rows = pages(ctx, "get_board_digest", "parts")
    assert len(rows) == len(pages(ctx, "get_facts", "items", kinds=["components"]))
    assert all("pins" in r for r in rows)
    ic = next(r for r in rows if r.get("role") == "ic")
    assert "(" in ic["pins"] and "=" in ic["pins"]
    only = pages(ctx, "get_board_digest", "parts", role="ic", pins=False)
    assert only and all(r["role"] == "ic" and "pins" not in r for r in only)
    ctx.c.err("get_board_digest", "invalid_arguments", session=ctx.sid, sheet="no such sheet")


def test_project_docs_list_read_and_refuse(ctx: Ctx) -> None:
    root = ctx.board.parent
    (root / "docs").mkdir()
    (root / "docs" / "notes.md").write_text("# Board\n" + "line of text\n" * 600, encoding="utf-8")
    (root / "docs" / "page.html").write_text(
        "<html><body><h1>Hi</h1><p>there</p></body></html>", encoding="utf-8"
    )
    (root / "private").mkdir()
    (root / "private" / "secret.md").write_text("no", encoding="utf-8")
    (root / "b-backups").mkdir()
    (root / "b-backups" / "old.md").write_text("no", encoding="utf-8")
    listed = pages(ctx, "get_project_docs", "documents")
    assert [d["path"] for d in listed] == ["docs/notes.md", "docs/page.html"]
    chunks = pages(ctx, "get_project_docs", "chunks", path="docs/notes.md")
    assert len(chunks) > 3 and chunks[0]["text"].startswith("# Board")
    html = pages(ctx, "get_project_docs", "chunks", path="docs/page.html")
    assert "Hi" in html[0]["text"] and "<" not in html[0]["text"]
    for bad in ("../x.md", "private/secret.md", "b-backups/old.md", str(root / "docs" / "notes.md"), "docs"):
        ctx.c.err("get_project_docs", "invalid_arguments", session=ctx.sid, path=bad)
