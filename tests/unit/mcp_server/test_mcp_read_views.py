"""The compact read views of the agent tools over the real offline board session: facts rows, pins of a part
and parts of a net, plan rows with members and sheet names, cluster pages, schematic ties, flow trimming."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from board_support import board as synthetic_board
from board_support import part as synthetic_part
from golden_slices import committed_boards
from test_planner_tools import Ctx, fixed_clock, make_ctx  # noqa: F401  (fixed_clock is an autouse fixture)

from copperlint.chat.manager import ROLE_TOOLS
from copperlint.daemon import projectdocs as pd
from copperlint.daemon import readviews
from copperlint.daemon.assembly import AssemblyService
from copperlint.daemon.errors import ServiceError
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
    (root / "b.kicad_pro").write_text("{}", encoding="utf-8")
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


# ---- project documents: path safety ---------------------------------------------------------------


def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    for d in ("docs", "private", "copperlint", "backup-old"):
        (root / d).mkdir(parents=True)
    (root / "b.kicad_pro").write_text("{}", encoding="utf-8")
    (root / "readme.md").write_text("ok", encoding="utf-8")
    (root / "docs" / "a.md").write_text("A", encoding="utf-8")
    (root / "private" / "secret.md").write_text("PRIVATE", encoding="utf-8")
    (root / "copperlint" / "state.md").write_text("STATE", encoding="utf-8")
    return root


def refused(root: Path, raw: str) -> bool:
    try:
        pd.resolve(root, raw)
    except pd.DocPathError:
        return True
    return False


@pytest.mark.parametrize(
    "raw",
    [
        "private./secret.md",
        "private /secret.md",
        "copperlint./state.md",
        "private::$INDEX_ALLOCATION/secret.md",
        "readme.md:hidden.md",
        "readme.md.",
        "readme.md ",
        "C:/x.md",
        "C:x.md",
        "../x.md",
        "/etc/x.md",
        "private/secret.md",
        "PRIVATE/secret.md",
        "docs",
    ],
)
def test_project_doc_paths_refused(tmp_path: Path, raw: str) -> None:
    root = project(tmp_path)
    assert refused(root, raw)
    assert not refused(root, "docs/a.md")


@pytest.mark.skipif(sys.platform != "win32", reason="8.3 names and hard links of this test are Windows")
def test_project_doc_windows_aliases(tmp_path: Path) -> None:
    root = project(tmp_path)
    out = subprocess.run(["cmd", "/c", "dir", "/x", str(root)], capture_output=True, text=True).stdout
    shorts = {ln.split()[-2]: ln.split()[-1] for ln in out.splitlines() if "~" in ln and len(ln.split()) >= 2}
    for short, long in shorts.items():
        if long.lower() in ("private", "copperlint"):
            assert refused(root, f"{short}/{'secret' if long.lower() == 'private' else 'state'}.md")
    (tmp_path / "outside.md").write_text("OUT", encoding="utf-8")
    os.link(tmp_path / "outside.md", root / "hard.md")
    assert refused(root, "hard.md")
    assert "hard.md" not in [d["path"] for d in pd.list_docs(root)[0]]


def test_project_root_needs_a_project_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = project(tmp_path)
    assert pd.project_root(root / "b.kicad_pcb") == root
    (root / "b.kicad_pro").unlink()
    with pytest.raises(pd.DocPathError):
        pd.project_root(root / "b.kicad_pcb")
    (root / "b.kicad_pro").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: root))
    with pytest.raises(pd.DocPathError):
        pd.project_root(root / "b.kicad_pcb")
    (root / "Downloads").mkdir()
    (root / "Downloads" / "b.kicad_pro").write_text("{}", encoding="utf-8")
    with pytest.raises(pd.DocPathError):
        pd.project_root(root / "Downloads" / "b.kicad_pcb")


def test_extractor_writes_utf8(tmp_path: Path) -> None:
    text = "R = 10 \u03a9, I \u2264 5 mA, \ud55c\uad6d\uc5b4 \ub370\uc774\ud130\uc2dc\ud2b8"
    f = tmp_path / "d.html"
    f.write_text(f"<html><body><p>{text}</p></body></html>", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-I", "-m", "copperlint.io.doc_extract", str(f)], capture_output=True, check=True
    )
    assert json.loads(proc.stdout.decode("utf-8"))["pages"] == [text]


# ---- digest bounds --------------------------------------------------------------------------------


def uuid_of(i: int) -> str:
    return f"{i:08x}-0000-4000-8000-{i:012x}"


def digest_board(sheets: int, pins: int) -> str:
    parts = []
    for i in range(sheets):
        name = f"Sheet {i}"
        extra = f'(property "Sheetname" "{name}") (path "/{uuid_of(i + 1)}/{uuid_of(5000 + i)}")'
        parts.append(synthetic_part(f"R{i + 1}", 2 * i, 0, [("1", "", "A"), ("2", "", "B")], extra=extra))
    big = [(str(n), f"PIN_{n}_WITH_A_LONG_NAME", f"NET_{n}") for n in range(1, pins + 1)]
    extra = f'(property "Sheetname" "Big") (path "/{uuid_of(900)}/{uuid_of(9000)}")'
    parts.append(synthetic_part("U1", 0, 20, big, extra=extra))
    return synthetic_board(*parts)


def test_digest_is_bounded_with_many_pins_and_sheets(tmp_path: Path) -> None:
    for x in make_ctx(tmp_path, digest_board(90, 324)):
        first = x.c.ok("get_board_digest", session=x.sid)
        assert size(first) <= BUDGET
        assert len(first["sheets"]) + first["sheets_more"] == 91
        rows = pages(x, "get_board_digest", "parts")
        u1 = next(r for r in rows if r["ref"] == "U1")
        assert u1["pins_more"] == 324 - len(u1["pins"].split(" "))
        assert len(u1["pins"]) <= readviews.PINS_CHARS
        one = x.c.ok("get_board_digest", session=x.sid, sheet="Sheet 3", role="passive")
        assert [r["ref"] for r in one["parts"]] == ["R4"]
        by_id = x.c.ok("get_board_digest", session=x.sid, sheet=readviews.short_id(f"/{uuid_of(4)}"))
        assert [r["ref"] for r in by_id["parts"]] == ["R4"]
        none = x.c.ok("get_board_digest", session=x.sid, sheet="Sheet 3", role="no-such-role")
        assert none["parts"] == []


def test_sheet_tree_hangs_children_of_partless_sheets_on_the_nearest_listed_sheet(tmp_path: Path) -> None:
    a, b, c = uuid_of(1), uuid_of(2), uuid_of(3)
    parts = [
        synthetic_part(
            "R1", 0, 0, [("1", "", "A")], extra=f'(property "Sheetname" "Top") (path "/{a}/{uuid_of(10)}")'
        ),
        synthetic_part(
            "R2",
            5,
            0,
            [("1", "", "A")],
            extra=f'(property "Sheetname" "Deep") (path "/{a}/{b}/{c}/{uuid_of(11)}")',
        ),
    ]
    for x in make_ctx(tmp_path, synthetic_board(*parts)):
        tree = x.c.ok("get_board_digest", session=x.sid)["sheets"]
        deep = next(r for r in tree if r["name"] == "Deep")
        assert deep["parent"] == readviews.short_id(f"/{a}")


# ---- assembly adapter -----------------------------------------------------------------------------


def test_cluster_cursor_with_a_dotted_cluster_id() -> None:
    rows = [{"ref": f"R{i}"} for i in range(5)]
    head = {"plan_hash": "sha256:" + "ab" * 32, "state_hash": None}
    kind = "cluster:cl.dot.id"
    first = AssemblyService._page(  # pyright: ignore[reportPrivateUsage]
        None,  # pyright: ignore[reportArgumentType]
        kind, None, head, rows, None, head["plan_hash"], first_only=False, key="members", rows_per=2,
    )  # fmt: skip
    cur = first["page"]["next_cursor"]
    assert cur
    second = AssemblyService._page(  # pyright: ignore[reportPrivateUsage]
        None,  # pyright: ignore[reportArgumentType]
        kind, None, head, rows, cur, head["plan_hash"], first_only=False, key="members", rows_per=2,
    )  # fmt: skip
    assert [r["ref"] for r in second["members"]] == ["R2", "R3"]


class _Inputs:
    def __init__(self, static: Any, facts: Any) -> None:
        self.static, self.facts = static, facts


class _Sess:
    def __init__(self, inputs: Any) -> None:
        self.inputs = inputs

    def planner_inputs(self) -> Any:
        if isinstance(self.inputs, Exception):
            raise self.inputs
        return self.inputs


def card_of(n: int) -> dict[str, Any]:
    return {"cluster": {"members": [[f"R{i}", "10k", "unknown"] for i in range(1, n + 1)], "more": 0}}


def test_card_packages_survive_a_busy_board_and_stay_in_budget() -> None:
    svc = AssemblyService.__new__(AssemblyService)
    svc.s = _Sess(ServiceError("kicad_busy", "busy"))  # pyright: ignore[reportAttributeAccessIssue]
    card = card_of(3)
    assert svc.fill_card_packages(card) is card and card["cluster"]["members"][0][2] == "unknown"
    fps = [synthetic_footprint(i) for i in range(1, 9)]
    static = SimpleNamespace(footprints=tuple(fps))
    facts = {"components": [{"id": f.key, "ref": f.ref, "package_class": "chip_0603"} for f in fps]}
    svc.s = _Sess(_Inputs(static, facts))  # pyright: ignore[reportAttributeAccessIssue]
    card = card_of(8)
    svc.fill_card_packages(card)
    assert card["cluster"]["members"][0][2] == "chip_0603"
    assert len(json.dumps(card, separators=(",", ":"))) <= 1500


def synthetic_footprint(i: int) -> Any:
    from copperlint.core.model import Footprint

    return Footprint(ref=f"R{i}", fp_uuid=uuid_of(i), lib_id="L:R", pads=(), symbol_path=f"/{uuid_of(i)}")


def test_planner_role_reads_the_new_tools() -> None:
    assert {"get_pins", "get_board_digest", "get_project_docs", "get_netgraph"} <= set(ROLE_TOOLS["planner"])


def test_netgraph_views_page_and_repeat(ctx: Ctx) -> None:
    first = ctx.c.ok("get_netgraph", session=ctx.sid, view="summary")
    head = first["head"]
    assert head["schema"] == "copperlint/netgraph@0" and "1/(k-1)" in head["weighting"] and head["sheets"]
    lines: list[Any] = pages(ctx, "get_netgraph", "lines", view="text")
    assert lines == pages(ctx, "get_netgraph", "lines", view="text")  # same board, same text
    assert lines[0].startswith("# ") and any(x.startswith("  ") for x in lines)
    forest = pages(ctx, "get_netgraph", "rows", view="forest")
    assert sum(1 for r in forest if "m" in r) == head["masters"]
    u1 = pages(ctx, "get_netgraph", "rows", view="edges", refs=["U1"])
    assert u1 and all("U1" in (e["a"], e["b"]) for e in u1)
    assert ctx.c.ok("get_netgraph", session=ctx.sid, view="clusters")["head"]["method"]
    ctx.c.err("get_netgraph", "no_plan", session=ctx.sid, view="check")
    spec = {"groups": [{"id": "all", "children": [{"id": "u1", "members": ["U1"]}]}]}
    chk = ctx.c.ok("get_netgraph", session=ctx.sid, view="check", plan=spec, rows="all")
    assert chk["head"]["schema"] == "copperlint/plancheck@0" and chk["head"]["totals"]["unassigned"] > 0
    assert [r["id"] for r in chk["rows"]] == ["all", "u1"]
    flagged = ctx.c.ok("get_netgraph", session=ctx.sid, view="check", plan=spec)  # the default
    assert [r["id"] for r in flagged["rows"]] == ["u1"] and flagged["rows"][0]["flags"] == ["lone"]
    assert flagged["head"]["rows"].startswith("flagged 1 of 2")
    none = ctx.c.ok("get_netgraph", session=ctx.sid, view="check", plan=spec, rows="none")
    assert none["rows"] == [] and none["head"]["totals"] == chk["head"]["totals"]
    ctx.c.ok("propose_assembly", session=ctx.sid, start="proposal")
    stored = ctx.c.ok("get_netgraph", session=ctx.sid, view="check")
    rows = pages(ctx, "get_netgraph", "rows", view="check", rows="all")
    assert stored["head"]["totals"]["groups"] == len(rows)


def test_netgraph_check_follows_the_stored_plan_and_its_params(ctx: Ctx) -> None:
    first = ctx.c.ok("propose_assembly", session=ctx.sid, start="proposal")
    a = ctx.c.ok("get_netgraph", session=ctx.sid, view="check")
    spec = {"groups": [{"id": "all", "children": [{"id": "u1", "members": ["U1"]}]}]}
    ctx.c.ok(
        "propose_assembly",
        session=ctx.sid,
        start="planner",
        plan=spec,
        fill=False,
        replace=True,
        expected_doc_hash=first["doc_hash_after"],
    )
    b = ctx.c.ok("get_netgraph", session=ctx.sid, view="check")
    assert b["head"]["totals"]["groups"] == 2 != a["head"]["totals"]["groups"]
    refs = [x["data"]["ref"] for x in ctx.c.ok("get_facts", session=ctx.sid, kinds=["components"])["items"]]
    big = {"groups": [{"id": "big", "members": refs[:10]}]}
    before = ctx.c.ok("get_netgraph", session=ctx.sid, view="check", plan=big, rows="all")["rows"][0]
    assert "parts>3" not in before.get("flags", [])
    ctx.c.ok(
        "propose_assembly", session=ctx.sid, ops=[{"op": "params", "params": {"split": {"start_parts": 3}}}]
    )
    after = ctx.c.ok("get_netgraph", session=ctx.sid, view="check", plan=big)["rows"][0]
    assert "parts>3" in after["flags"]


@pytest.mark.parametrize(
    "plan",
    [
        "a: &x {id: g, members: [U1]}\ngroups: [*x, *x, *x]\n",
        "groups:\n" + "".join("  " * i + f"- id: d{i}\n" + "  " * i + "  children:\n" for i in range(30)),
        {"groups": [{"id": "g", "members": 5, "children": 7, "region": ["x"]}], "regions": 5},
        {"groups": 5, "unassigned_ok": 7},
        {"groups": [{"id": "g", "members": ["U1"], "region": ["x"]}]},  # passes the author, not the model
        {"groups": [{"id": "g", "members": ["U1"], "region": {"id": "x"}}]},
        {
            "groups": [{"id": "g", "region": "r", "members": ["U1"]}],
            "regions": [{"id": "r", "polygon_mm": "abc"}],
        },
        "[" * 5000 + "]" * 5000,
    ],
)
def test_netgraph_check_survives_hostile_plans(ctx: Ctx, plan: Any) -> None:
    out = ctx.c.ok("get_netgraph", session=ctx.sid, view="check", plan=plan)
    assert out["head"]["spec_errors_n"] >= 1
    assert size(out) <= BUDGET + 2000


def test_netgraph_refuses_an_oversized_plan(ctx: Ctx) -> None:
    huge = {"groups": [{"id": f"g{i}", "members": ["U1"] * 20} for i in range(4000)]}
    ctx.c.err("get_netgraph", "invalid_arguments", session=ctx.sid, view="check", plan=huge)


def test_netgraph_blocks_limits_and_no_part_positions(ctx: Ctx) -> None:
    head = ctx.c.ok("get_netgraph", session=ctx.sid, view="summary")["head"]
    assert head["limits"]["leaf_parts"] == 12 and head["board"]["w_mm"] and "outline" in head["board"]["from"]
    assert "1/4" in head["weighting"] and "rule" in head["control"]
    assert len(head["board"]["box_mm"]) == 4 and "y grows down" in head["board"]["frame"]
    blocks = ctx.c.ok("get_netgraph", session=ctx.sid, view="blocks")  # the head only, by default
    assert (
        blocks["head"]["source"] == "clusters"
        and blocks["rows"] == []
        and "rows: all" in blocks["head"]["rows"]
    )
    blocks = ctx.c.ok("get_netgraph", session=ctx.sid, view="blocks", rows="all")
    assert blocks["head"]["source"] == "clusters" and blocks["rows"]
    spec = {"groups": [{"id": "a", "members": ["U1"]}, {"id": "b", "members": ["U2", "U3"]}]}
    planned = ctx.c.ok("get_netgraph", session=ctx.sid, view="blocks", plan=spec, rows="all")
    assert planned["head"]["source"] == "plan" and all(
        {r["a"], r["b"]} <= {"a", "b"} for r in planned["rows"]
    )
    before = [pages(ctx, "get_netgraph", "lines", view="text")]
    before.append(ctx.c.ok("get_netgraph", session=ctx.sid, view="check", plan=spec)["head"])
    refs = [x["data"]["ref"] for x in ctx.c.ok("get_facts", session=ctx.sid, kinds=["components"])["items"]]
    moves = [{"tool": "nudge", "args": {"ref": r, "dx_mm": 1.5, "dy_mm": -0.5}} for r in refs[:5]]
    ctx.c.ok("apply_actions", session=ctx.sid, actions=moves)
    after = [pages(ctx, "get_netgraph", "lines", view="text")]
    after.append(ctx.c.ok("get_netgraph", session=ctx.sid, view="check", plan=spec)["head"])
    assert after == before  # parts moved: no output changes


def test_netgraph_blocks_cache_follows_the_stored_plan(ctx: Ctx) -> None:
    first = ctx.c.ok("propose_assembly", session=ctx.sid, start="proposal")
    a = ctx.c.ok("get_netgraph", session=ctx.sid, view="blocks")
    assert a["head"]["source"] == "stored plan" and a == ctx.c.ok(
        "get_netgraph", session=ctx.sid, view="blocks"
    )
    spec = {"groups": [{"id": "a", "members": ["U1"]}, {"id": "b", "members": ["U2", "U3"]}]}
    ctx.c.ok(
        "propose_assembly",
        session=ctx.sid,
        start="planner",
        plan=spec,
        fill=False,
        replace=True,
        expected_doc_hash=first["doc_hash_after"],
    )
    b = ctx.c.ok("get_netgraph", session=ctx.sid, view="blocks", rows="all")
    assert b["graph_state"] != a["graph_state"]
    assert all({r["a"], r["b"]} <= {"a", "b"} for r in b["rows"])
