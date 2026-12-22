"""Stage tool sets (profiles): which tools each stage lists, how a client picks one at connection, the
refusal of a tool outside it, the user setting that gates it, the flow-following mode with
``notifications/tools/list_changed``, the stdio flag, and the chat roles with and without stage tools."""

from __future__ import annotations

import argparse
import io
import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from conftest import Env, MakeEnv, McpClient
from test_chat_panel import Setup, reply
from test_mcp_golden_and_stdio import info_of

from copperlint.chat.manager import ROLE_PROFILE, ROLE_TOOLS, ROLES, role_ops, role_tools, tool_specs
from copperlint.daemon import settings
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.runtime import Config, Paths, load_config
from copperlint.daemon.wire import Request
from copperlint.flow.model import STAGES
from copperlint.mcp import prompts, schemas
from copperlint.mcp.protocol import INSTRUCTIONS
from copperlint.mcp.stdio import StdioShim, sse_messages

ROOT = Path(__file__).resolve().parents[3]
SKILLS = ROOT / "skills"
JsonDict = dict[str, Any]


def size(tools: list[JsonDict]) -> int:
    return len(json.dumps(tools, separators=(",", ":")))


def named_tools(text: str) -> set[str]:
    """Every tool or old tool name a text names (as a whole word)."""
    names = set(schemas.TOOL_NAMES) | set(schemas.ALIASES)
    return {n for n in names if re.search(rf"(?<![\w-]){n}(?![\w-])", text)}


# ---- the profiles -----------------------------------------------------------------------------------------


def test_profiles_cover_every_tool_and_all_is_the_catalogue() -> None:
    assert schemas.PROFILE_NAMES == ("planner", "placer", "assembly", "all")
    assert schemas.profile_tools("all") == schemas.profile_tools() == schemas.TOOL_NAMES
    stages = set(schemas.PROFILE_COMMON)
    for p, tools in schemas.STAGE_PROFILES.items():
        assert set(tools) <= set(schemas.TOOL_NAMES), p
        assert not set(tools) & set(schemas.PROFILE_COMMON), p  # common tools are listed once, in common
        listed = schemas.profile_tools(p)
        assert set(schemas.PROFILE_COMMON) <= set(listed)
        assert list(listed) == [n for n in schemas.TOOL_NAMES if n in listed]  # catalogue order
        stages |= set(tools)
    assert stages == set(schemas.TOOL_NAMES)  # every tool belongs to some stage


def test_profile_membership_by_stage() -> None:
    planner, placer, assembly = (set(schemas.profile_tools(p)) for p in ("planner", "placer", "assembly"))
    # the planner reads and proposes; it never moves a part
    assert {
        "get_planner_context",
        "propose_intent",
        "get_netgraph",
        "get_project_docs",
        "propose_assembly",
    } <= planner
    assert not {"apply_actions", "apply_fix", "transaction", "run_placer", "assembly_step"} & planner
    # the placer moves parts and runs the placer and DRC; it never writes intent; it reads variant sets
    assert {
        "get_assembly",
        "apply_actions",
        "apply_fix",
        "transaction",
        "overlays",
        "run_placer",
        "run_drc",
        "export_copy",
    } <= placer
    assert not {"propose_intent", "propose_assembly", "get_planner_context", "assembly_step"} & placer
    # the assembly runs the plan's steps
    assert {"get_assembly", "assembly_step", "propose_assembly", "overlays"} <= assembly
    assert not {"apply_actions", "run_placer", "propose_intent"} & assembly
    assert schemas.profiles_of("get_flow") == ("planner", "placer", "assembly")
    assert schemas.profiles_of("run_placer") == ("placer",)
    assert schemas.profiles_of("get_lint_report") == ("planner", "placer", "assembly")


def test_hidden_aliases_follow_their_tool() -> None:
    for old, alias in schemas.ALIASES.items():
        assert schemas.profiles_of(old) == schemas.profiles_of(alias.tool), old
        for p in schemas.PROFILE_NAMES:
            tools = schemas.profile_tools(p)
            assert schemas.in_tools(old, tools) == (alias.tool in tools), (old, p)
    assert not schemas.in_tools("begin", schemas.profile_tools("planner"))  # transaction: placer only
    assert schemas.in_tools("get_violation", schemas.profile_tools("planner"))  # get_lint_report


def test_flow_stages_map_to_profiles() -> None:
    assert set(schemas.STAGE_OF_FLOW) == set(STAGES)
    assert schemas.stage_profiles("plan") == ("planner",)
    assert schemas.stage_profiles("assemble") == ("planner", "assembly")
    assert schemas.stage_profiles("refine") == ("placer",)
    assert schemas.stage_profiles(None) == ("placer",)  # placed and checked: polish and DRC


# Tools a text names only to say they are not its own ("no apply_actions, apply_fix, transaction";
# "assembly_step ... you do not run it from here"): they must stay out of that profile.
NOT_USED = {
    "copperlint-planner": {"apply_actions", "apply_fix", "transaction", "assembly_step"},
    "plan_board": {"apply_actions", "apply_fix", "transaction"},
}
SKILL_PROFILES = {"copperlint-planner": ("planner",), "copperlint-placer": ("placer",)}
PROMPT_PROFILES = {"plan_board": ("planner",), "place_board": ("placer",), "assemble_board": ("assembly",)}


@pytest.mark.parametrize("skill", sorted(SKILL_PROFILES))
def test_every_tool_a_skill_names_is_in_its_profile(skill: str) -> None:
    folder = SKILLS / skill
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(folder.rglob("*.md")))
    named = named_tools(text)
    assert named, skill
    tools = schemas.profile_tools(*SKILL_PROFILES[skill])
    negated = NOT_USED.get(skill, set())
    missing = sorted(n for n in named - negated if not schemas.in_tools(n, tools))
    assert not missing, f"{skill} names {missing}, not in its profile"
    for n in negated:
        assert n in named and not schemas.in_tools(n, tools), n


def test_the_flow_skill_finds_each_stage_s_tools_in_that_stage_s_profiles() -> None:
    text = (SKILLS / "copperlint-flow" / "SKILL.md").read_text(encoding="utf-8")
    union = schemas.profile_tools("planner", "placer", "assembly")
    assert named_tools(text) <= set(union)
    # the stage table: what each stage of the flow is done with
    rows = {m[1]: m[2] for m in re.finditer(r"^\| ([a-z]+)[^|]*\| [^|]+ \| (.+) \|$", text, re.M)}
    for stage in ("plan", "assemble", "place", "refine", "check"):
        tools = schemas.profile_tools(*schemas.stage_profiles(stage))
        named = named_tools(rows[stage])
        assert all(schemas.in_tools(n, tools) for n in named), (stage, named)
    assert schemas.in_tools("get_netgraph", schemas.profile_tools(*schemas.stage_profiles("assemble")))


@pytest.mark.parametrize("prompt", sorted(PROMPT_PROFILES))
def test_every_tool_a_prompt_names_is_in_its_profile(prompt: str) -> None:
    msgs = prompts.get_prompt(prompt, {"session_id": "s1"})["messages"]
    named = named_tools(" ".join(m["content"]["text"] for m in msgs))
    tools = schemas.profile_tools(*PROMPT_PROFILES[prompt])
    negated = NOT_USED.get(prompt, set())
    assert not [n for n in named - negated if not schemas.in_tools(n, tools)], prompt
    assert not [n for n in negated if schemas.in_tools(n, tools)], prompt


def test_tools_list_size_of_each_profile() -> None:
    sizes = {p: size(schemas.tool_list(names=schemas.profile_tools(p))) for p in schemas.PROFILE_NAMES}
    assert sizes["all"] == size(schemas.tool_list()) < 31_000
    for p in schemas.STAGE_PROFILES:
        # about 19.7 kB planner, 18.3 kB placer, 15.7 kB assembly against 29.3 kB for all
        assert sizes[p] < 20_000 and sizes[p] < sizes["all"] * 3 // 4, (p, sizes[p])


GUIDES = [ROOT / "docs" / "site" / "guide" / "daemon-mcp.md"] + sorted(
    (ROOT / "docs" / "site").glob("*/guide/daemon-mcp.md")
)


@pytest.mark.parametrize("guide", GUIDES, ids=lambda p: p.parent.parent.name)
def test_the_mcp_guide_lists_each_profile_as_the_code_has_it(guide: Path) -> None:
    """The profile table of the MCP guide (English and each translation): the tools a profile adds, its tool
    count, and its tools/list size within 0.5 kB; the guide names every tool of the catalogue."""
    text = guide.read_text(encoding="utf-8")
    assert set(schemas.TOOL_NAMES) <= set(re.findall(r"`([a-z_]+)`", text)), guide
    for p in schemas.PROFILE_NAMES:
        row = re.search(rf"^\| `{p}`[^|]*\| ([^|]+) \| ([^|]+) \|$", text, re.M)
        assert row is not None, (guide, p)
        if p != "all":
            assert set(re.findall(r"`([a-z_]+)`", row[1])) == set(schemas.STAGE_PROFILES[p]), (guide, p)
        names = schemas.profile_tools(p)
        count, kb = re.findall(r"\d+(?:\.\d+)?", row[2])
        assert int(count) == len(names), (guide, p, row[2])
        assert abs(float(kb) * 1000 - size(schemas.tool_list(names=names))) <= 500, (guide, p, row[2])
    if guide == GUIDES[0]:
        assert f"The server offers {len(schemas.TOOL_NAMES)} tools:" in text


# ---- MCP clients ------------------------------------------------------------------------------------------


def client(env: Env, profile: str | None = None, header: str | None = None) -> McpClient:
    c = McpClient(env.server.port, env.token, path=f"/mcp?profile={profile}" if profile else "/mcp")
    if header:
        r = c.rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
            use_session=False,
            headers={"Copperlint-Profile": header},
        )
        c.session_id = r.headers["mcp-session-id"]
        c.version = r.json()["result"]["protocolVersion"]
        assert c.http("POST", {"jsonrpc": "2.0", "method": "notifications/initialized"}).status == 202
    else:
        c.initialize()
    return c


def listed(c: McpClient) -> list[str]:
    return [t["name"] for t in c.rpc("tools/list").json()["result"]["tools"]]


def test_a_client_picks_a_profile_at_connection(make_env: MakeEnv) -> None:
    env = make_env(Config(mcp_stage_profiles="connect"))
    for p in schemas.PROFILE_NAMES:
        c = client(env, p)
        assert listed(c) == list(schemas.profile_tools(p)), p
    plain = client(env)
    assert listed(plain) == list(schemas.TOOL_NAMES)  # no profile asked: every tool
    by_header = client(env, header="placer")
    assert listed(by_header) == list(schemas.profile_tools("placer"))
    init = McpClient(env.server.port, env.token, path="/mcp?profile=planner").initialize().json()["result"]
    assert init["capabilities"]["tools"] == {"listChanged": False}
    note = "\nTool set: planner only; other tools are refused (profile=all: every tool)."
    assert init["instructions"] == INSTRUCTIONS + note


def test_a_tool_outside_the_profile_is_refused_with_a_plain_error(make_env: MakeEnv) -> None:
    env = make_env(Config(mcp_stage_profiles="connect"))
    c = client(env, "planner")
    env.open_board(c)
    err = c.err("run_placer", "not_in_profile")
    assert err["message"].startswith(
        "run_placer is not in this connection's tools: it has the planner tool set"
    )
    assert "run_placer is in the placer tool set" in err["message"]
    assert "profile=placer, or profile=all" in err["message"]
    assert "copperlint mcp-stdio --profile placer" in err["hint"] and "/mcp?profile=placer" in err["hint"]
    assert err["details"] == {
        "tool": "run_placer",
        "profile": "planner",
        "mode": "connect",
        "in_profiles": ["placer"],
    }
    # an old name is refused or allowed as the tool it became
    assert c.err("begin", "not_in_profile")["details"]["in_profiles"] == ["placer"]
    out, _ = c.call("get_violation", violation="nope")
    assert out.get("error", {}).get("code") != "not_in_profile"
    assert not c.call("get_planner_context", kind="kinds")[1]
    # a common tool is in every profile
    assert not c.call("get_flow")[1]


def test_with_the_setting_off_every_client_gets_every_tool(
    make_env: MakeEnv, caplog: pytest.LogCaptureFixture
) -> None:
    env = make_env()  # default: off
    assert Config().mcp_stage_profiles == "off"
    logging.getLogger(f"copperlint.daemon.{env.daemon.instance_id}").addHandler(caplog.handler)
    with caplog.at_level(logging.INFO):
        a = McpClient(env.server.port, env.token, path="/mcp?profile=planner")
        result = a.initialize().json()["result"]
        b = McpClient(env.server.port, env.token, path="/mcp?profile=placer")
        b.initialize()
    assert result["instructions"].endswith(
        "Tool set: all (stage tool sets are off; profile=planner ignored)."
    )
    assert result["capabilities"]["tools"] == {"listChanged": False}
    assert listed(a) == list(schemas.TOOL_NAMES)
    env.open_board(a)
    assert a.call("run_placer")[0].get("error", {}).get("code") != "not_in_profile"
    said = [r for r in caplog.records if "stage tool sets are off" in r.getMessage()]
    assert len(said) == 1  # said once, not per connection
    plain = McpClient(env.server.port, env.token).initialize().json()["result"]
    assert plain["instructions"] == INSTRUCTIONS


def test_every_tool_set_note_keeps_the_instructions_short() -> None:
    from copperlint.mcp.protocol import INSTRUCTIONS_MAX, profile_note
    from copperlint.mcp.tools import McpSession

    for mode in ("off", "connect", "dynamic"):
        for p in (None, *schemas.PROFILE_NAMES):
            ms = McpSession("x", "v", 0.0, 0.0)
            ms.profile_mode, ms.profile = mode, p
            assert len(INSTRUCTIONS + profile_note(ms)) <= INSTRUCTIONS_MAX, (mode, p)


def test_an_unknown_profile_is_refused_at_connection(make_env: MakeEnv) -> None:
    env = make_env(Config(mcp_stage_profiles="connect"))
    r = McpClient(env.server.port, env.token, path="/mcp?profile=router").rpc(
        "initialize", {"protocolVersion": "2025-11-25"}, use_session=False
    )
    assert r.status == 400
    err = r.json()["error"]
    assert err["code"] == -32602 and "planner, placer, assembly, all" in err["message"]


def test_dynamic_follows_the_flow_stage_and_says_when_the_list_changes(make_env: MakeEnv) -> None:
    env = make_env(Config(mcp_stage_profiles="dynamic"))
    c = client(env)
    init = McpClient(env.server.port, env.token).initialize().json()["result"]
    assert init["capabilities"]["tools"] == {"listChanged": True}
    assert init["instructions"].endswith(
        "Tool set: the board's flow stage; it changes with the stage (list_changed)."
    )
    assert listed(c) == list(schemas.TOOL_NAMES)  # no board yet: nothing to narrow by
    env.open_board(c)
    board = env.board
    stage = board.flow()["current"]
    want = list(schemas.profile_tools(*schemas.stage_profiles(stage)))
    # the open_session answer itself came as a short stream (the list changed); now the list is the stage's
    assert listed(c) == want and stage in ("plan", "datasheets", "approve", "parts", "outline")
    assert c.err("run_placer", "not_in_profile")["details"]["stage"] == stage
    # the person approves, the flow moves to place: the next answer carries list_changed first
    real = board.flow

    def placed() -> JsonDict:
        return {**real(), "current": "place"}

    board.flow = placed  # type: ignore[method-assign]
    env.clock.now += 10
    r = c.rpc("ping")
    assert r.status == 200 and r.headers["content-type"].startswith("text/event-stream")
    msgs = [json.loads(m) for m in sse_messages(r.body.decode())]
    assert msgs[0] == {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    assert msgs[1]["result"] == {} and len(msgs) == 2
    again = c.rpc("ping")  # said once
    assert again.headers["content-type"].startswith("application/json")
    assert listed(c) == list(schemas.profile_tools("placer"))
    assert c.call("run_placer")[0].get("error", {}).get("code") != "not_in_profile"
    # a client that accepts only JSON is never sent a stream; it sees the change at its next tools/list
    board.flow = real  # type: ignore[method-assign]
    env.clock.now += 10
    j = c.rpc("ping", headers={"Accept": "application/json"})
    assert j.headers["content-type"].startswith("application/json") and j.json()["result"] == {}
    assert listed(c) == want


def test_dynamic_keeps_a_profile_the_client_asked_for(make_env: MakeEnv) -> None:
    env = make_env(Config(mcp_stage_profiles="dynamic"))
    c = McpClient(env.server.port, env.token, path="/mcp?profile=assembly")
    res = c.initialize().json()["result"]
    assert (
        res["capabilities"]["tools"] == {"listChanged": False} and "Tool set: assembly" in res["instructions"]
    )
    env.open_board(c)
    assert listed(c) == list(schemas.profile_tools("assembly"))
    assert c.err("propose_intent", "not_in_profile")["details"]["mode"] == "dynamic"


def test_the_stdio_shim_passes_the_profile_and_unpacks_streams(make_env: MakeEnv) -> None:
    env = make_env(Config(mcp_stage_profiles="dynamic"))
    out = io.StringIO()
    shim = StdioShim(lambda refresh: info_of(env), io.StringIO(), out, io.StringIO(), profile="placer")
    for m in (
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ):
        shim.handle(json.dumps(m))
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [t["name"] for t in lines[1]["result"]["tools"]] == list(schemas.profile_tools("placer"))
    # a follower: the list_changed notification comes out as its own line before the answer
    out2 = io.StringIO()
    follower = StdioShim(lambda refresh: info_of(env), io.StringIO(), out2, io.StringIO())
    follower.handle(
        json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
        )
    )
    open_board = {"name": "open_session", "arguments": {"mode": "offline", "board_path": str(env_board(env))}}
    follower.handle(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": open_board}))
    lines = [json.loads(x) for x in out2.getvalue().splitlines()]
    assert lines[1] == {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    assert lines[2]["id"] == 2 and lines[2]["result"]["isError"] is False


def env_board(env: Env) -> Path:
    from mcp_fakes import BOARD

    return BOARD


def test_sse_messages_reads_every_event() -> None:
    text = 'event: message\r\ndata: {"a":1}\r\n\r\nevent: message\ndata: {"b":2}\n\n: comment\n'
    assert sse_messages(text) == ['{"a":1}', '{"b":2}']
    assert sse_messages("") == []


def test_the_cli_takes_a_profile(capsys: pytest.CaptureFixture[str]) -> None:
    from copperlint.cli import main
    from copperlint.daemon import cli as daemon_cli

    p = argparse.ArgumentParser()
    daemon_cli.add_parsers(p.add_subparsers(dest="command"))
    ns = p.parse_args(["mcp-stdio", "--profile", "planner", "--no-start"])
    assert ns.profile == "planner" and ns.no_start
    assert p.parse_args(["mcp-stdio"]).profile is None
    with pytest.raises(SystemExit):
        p.parse_args(["mcp-stdio", "--profile", "router"])
    assert daemon_cli.mcp_stdio_command(lambda _n: "copperlint", "placer") == [
        "copperlint",
        "mcp-stdio",
        "--profile",
        "placer",
    ]
    assert main(["mcp-config", "--profile", "assembly"]) == 0
    printed = capsys.readouterr().out
    assert "mcp-stdio --profile assembly" in printed and "mcp.stage_profiles" in printed


# ---- the setting ------------------------------------------------------------------------------------------


def test_config_toml_and_the_window_settings(tmp_path: Path) -> None:
    conf = tmp_path / "config.toml"
    conf.write_text('[mcp]\nstage_profiles = "dynamic"\n[chat]\nstage_tools = false\n', encoding="utf-8")
    cfg = load_config(conf)
    assert cfg.mcp_stage_profiles == "dynamic" and cfg.chat_stage_tools is False and not cfg.warnings
    conf.write_text('[mcp]\nstage_profiles = "always"\n', encoding="utf-8")
    bad = load_config(conf)
    assert bad.mcp_stage_profiles == "off" and "must be one of off, connect, dynamic" in bad.warnings[0]
    paths = Paths(tmp_path / "run", tmp_path / "data", conf)
    cfg = Config()
    view = settings.update(paths, cfg, {"mcp.stage_profiles": "connect"})
    assert cfg.mcp_stage_profiles == "connect"
    rows = {r["key"]: r for r in view["settings"]}
    assert rows["mcp.stage_profiles"] == {
        "key": "mcp.stage_profiles",
        "value": "connect",
        "default": "off",
        "choices": ["off", "connect", "dynamic"],
        "kind": "choice",
        "saved": True,
        "description": settings.BY_KEY["mcp.stage_profiles"].description,
    }
    assert rows["chat.stage_tools"]["value"] is True and rows["chat.stage_tools"]["saved"] is False
    with pytest.raises(ServiceError, match="must be true or false"):
        settings.update(paths, cfg, {"chat.stage_tools": "no", "mcp.stage_profiles": "off"})
    assert cfg.mcp_stage_profiles == "connect"  # all or nothing
    with pytest.raises(ServiceError, match="unknown setting"):
        settings.update(paths, cfg, {"mcp.tools": "x"})
    # the next start: the window's choice wins over config.toml
    fresh = load_config(conf)
    settings.apply_saved(paths, fresh)
    assert fresh.mcp_stage_profiles == "connect"
    doc = json.loads(settings.path(paths).read_text(encoding="utf-8"))
    assert doc == {"schema": "copperlint/settings@0", "values": {"mcp.stage_profiles": "connect"}}


def test_only_the_window_changes_the_settings(env: Env) -> None:
    from copperlint.daemon import api

    c = McpClient(env.server.port, env.token)
    import http.client

    for method in ("GET", "POST"):
        conn = http.client.HTTPConnection("127.0.0.1", env.server.port, timeout=30)
        body = json.dumps({"values": {"mcp.stage_profiles": "connect"}}).encode()
        conn.request(
            method,
            "/api/v1/settings",
            body=body if method == "POST" else None,
            headers={
                "Authorization": f"Bearer {c.token}",
                "Host": f"127.0.0.1:{env.server.port}",
                "Content-Type": "application/json",
            },
        )
        assert conn.getresponse().status == 403, method
        conn.close()
    assert env.daemon.config.mcp_stage_profiles == "off"
    req = Request(
        method="POST",
        path="/api/v1/settings",
        query={},
        headers={},
        body=json.dumps({"values": {"mcp.stage_profiles": "dynamic"}}).encode(),
        auth="cookie",
    )
    r = api._settings_set(env.server, req, re.match("", ""))  # pyright: ignore[reportPrivateUsage, reportArgumentType]
    assert r.status == 200 and env.daemon.config.mcp_stage_profiles == "dynamic"
    # a connection made now follows the stage; the earlier ones keep what they had
    assert McpClient(env.server.port, env.token).initialize().json()["result"]["capabilities"]["tools"] == {
        "listChanged": True
    }


# ---- the chat ---------------------------------------------------------------------------------------------

# Tool counts (and bytes of the tool list sent to the model) per role, setting off -> on:
# placer 15 (11.4 kB) -> 15, planner 16 (16.0 kB) -> 15 (14.8 kB, no preview), ask 8 -> 8, assembler 6 -> 6,
# flow 26 (23.0 kB) -> 17 at a planner stage (15.5 kB), 19 at a placer stage (13.2 kB),
# 20 at assemble (17.5 kB).


def test_chat_roles_with_and_without_stage_tools() -> None:
    for role in ROLES:
        assert role_ops(role, False) == frozenset(ROLE_TOOLS[role])
        on = role_ops(role, True, "plan")
        assert on <= frozenset(ROLE_TOOLS[role]), role  # never more than the role may do
        profile = ROLE_PROFILE[role]
        if profile is not None:
            assert on <= schemas.profile_ops(profile), role
    counts = {r: (len(role_tools(r)), len(role_tools(r, role_ops(r, True, "plan")))) for r in ROLES}
    assert counts == {
        "placer": (15, 15),
        "planner": (16, 15),
        "flow": (26, 17),
        "ask": (8, 8),
        "assembler": (6, 6),
    }
    assert set(role_tools("planner")) - set(role_tools("planner", role_ops("planner", True))) == {
        "preview_actions"
    }
    flow_place = role_tools("flow", role_ops("flow", True, "place"))
    assert "run_placer" in flow_place and "get_assembly" in flow_place and "propose_intent" not in flow_place
    flow_plan = role_tools("flow", role_ops("flow", True, "plan"))
    assert "propose_intent" in flow_plan and "apply_actions" not in flow_plan
    flow_asm = role_tools("flow", role_ops("flow", True, "assemble"))
    assert {"assembly_step", "propose_assembly", "get_netgraph"} <= set(flow_asm) and len(flow_asm) == 20
    assert size(tool_specs("flow", role_ops("flow", True, "place"))) < size(tool_specs("flow")) * 3 // 5


def test_a_chat_offers_its_stage_tools_and_says_why_others_are_refused(make_env: MakeEnv) -> None:
    env = make_env()
    assert env.daemon.config.chat_stage_tools is True  # the default
    s = Setup(env, [reply("", ("apply_actions", {"actions": [], "dry_run": True})), reply("ok")])
    cid = s.start(role="planner")
    view = s.chats.view(cid)
    assert view["stage_tools"] is True and view["tools"] == role_tools("planner", role_ops("planner", True))
    items = s.say(cid, "preview something")
    tool = next(m for m in items if m["role"] == "tool")
    err = json.loads(tool["text"])["error"]
    assert err["code"] == "invalid_arguments" and "planner stage's tools" in err["message"]
    _system, _msgs, offered = s.provider.seen[0]
    assert [t["name"] for t in offered] == role_tools("planner", role_ops("planner", True))
    # off: the role's every tool, as before
    env.daemon.config.chat_stage_tools = False
    s.provider.steps.append(reply("ok"))
    s.say(cid, "again")
    assert [t["name"] for t in s.provider.seen[-1][2]] == role_tools("planner")
    assert s.chats.view(cid)["stage_tools"] is False


def test_the_flow_chat_follows_the_board_stage(make_env: MakeEnv) -> None:
    env = make_env()
    s = Setup(env, [reply("ok"), reply("ok")])
    cid = s.start(role="flow")
    stage = env.board.flow()["current"]
    view = s.chats.view(cid)
    assert view["stage"] == stage and view["tools"] == role_tools("flow", role_ops("flow", True, stage))
    s.say(cid, "where are we")
    system, _m, offered = s.provider.seen[0]
    assert "Your tools are those of the board's current flow stage" in system
    assert "run_placer" not in [t["name"] for t in offered]
    real = env.board.flow
    env.board.flow = lambda: {**real(), "current": "place"}  # type: ignore[method-assign]
    items = s.say(cid, "go on")
    assert "run_placer" in [t["name"] for t in s.provider.seen[-1][2]]
    assert s.chats.view(cid)["stage"] == "place"
    said = [m["text"] for m in items if m["role"] == "notice" and "flow moved" in m.get("text", "")]
    assert said == ["The flow moved to the stage place; the model is now offered 19 tools for it."]
