"""A step the assembly keeps for a person, over a real daemon and a real offline board.

Only the window's login (its cookie with its CSRF value) answers such a step, as ``human:ui`` with source
``person``: the chat card's buttons send that answer straight to the window-only step route, so nothing that
speaks for a person passes through the chat. An MCP client, a script holding the bearer token and a chat model
cannot answer it, and an answer to a card that is no longer current is refused with a message to answer again.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from assembly_support import FAST_PARAMS, stripped_text
from conftest import Http, McpClient

from copperlint import assembling
from copperlint.chat.manager import ChatManager
from copperlint.chat.providers import ChatReply, ToolCall
from copperlint.daemon.assembly import AssemblyService
from copperlint.daemon.board import create_session
from copperlint.daemon.runtime import Config, Paths
from copperlint.daemon.server import DaemonServer
from copperlint.daemon.service import Daemon

BOARD = Path(__file__).resolve().parents[3] / "fixtures" / "boards" / "i2c-moisture-sensor"
STALE_HINT = "answer again on the current step"


class Scripted:
    """A chat model: replies in order (a text, or a list of tool calls), then ``[0]``."""

    name = "ollama"
    model = "scripted"
    endpoint = "http://127.0.0.1:11434"
    transport = "local"

    def __init__(self, replies: list[Any]) -> None:
        self.replies = replies
        self.seen: list[str] = []

    def chat(
        self,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        max_tokens: int,
    ) -> ChatReply:
        body = {"system": system, "messages": list(messages), "tools": [t["name"] for t in tools]}
        self.seen.append(json.dumps(body, default=str))
        r = self.replies.pop(0) if self.replies else "[0]"
        if isinstance(r, list):
            return ChatReply("", "", r, 1, 1, {"url": self.endpoint, "headers": [], "body": body})  # pyright: ignore[reportUnknownArgumentType]
        return ChatReply(str(r), "", [], 1, 1, {"url": self.endpoint, "headers": [], "body": body})

    def list_models(self) -> list[str]:
        return []


@dataclass
class Env:
    server: DaemonServer
    daemon: Daemon
    token: str
    c: McpClient
    sid: str
    cookie: str
    csrf: str
    kept: set[str]
    tmp: Path
    models: list[Scripted] = field(default_factory=lambda: [])
    replies: list[list[Any]] = field(default_factory=lambda: [])

    @property
    def port(self) -> int:
        return self.server.port

    def http(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        bearer: bool = False,
        cookie: str | None = "",
        csrf: str | None = "",
    ) -> Http:
        """One request as the window makes it (cookie, CSRF, same Origin); ``bearer`` adds the token."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"127.0.0.1:{self.port}")
            conn.putheader("Origin", f"http://127.0.0.1:{self.port}")
            if bearer:
                conn.putheader("Authorization", f"Bearer {self.token}")
            ck = self.cookie if cookie == "" else cookie
            if ck is not None:
                conn.putheader("Cookie", f"cl_ui_{self.port}={ck}")
            cs = self.csrf if csrf == "" else csrf
            if cs is not None:
                conn.putheader("X-Copperlint-CSRF", cs)
            data = json.dumps(body).encode() if body is not None else b""
            if method == "POST":
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", str(len(data or b"{}")))
            conn.endheaders((data or b"{}") if method == "POST" else None)
            r = conn.getresponse()
            return Http(r.status, {k.lower(): v for k, v in r.getheaders()}, r.read())
        finally:
            conn.close()

    def card(self, session: str | None = None) -> dict[str, Any]:
        """The current card once its step is prepared: a card slower than the server's short wait (a loaded
        machine) is answered ``preparing`` and is asked for again."""
        end = time.monotonic() + 120
        card = self.c.ok("get_assembly", session=session or self.sid)
        while card.get("status") == "preparing" and time.monotonic() < end:
            time.sleep(0.2)
            card = self.c.ok("get_assembly", session=session or self.sid)
        return card

    def chat(self, role: str, replies: list[Any] | None = None, **extra: Any) -> str:
        self.replies.append(list(replies or []))
        r = self.http(
            "POST",
            f"/api/v1/sessions/{self.sid}/chats",
            {"provider": "ollama", "model": "m", "role": role, **extra},
            cookie=None,
            csrf=None,
            bearer=True,
        )
        assert r.status == 200, r.body
        return str(r.json()["chat"])

    def items(self, cid: str) -> list[dict[str, Any]]:
        return self.server.chats.view(cid)["items"]

    def progress_log(self) -> list[dict[str, Any]]:
        sess = self.daemon.get_session(self.sid)
        doc = sess._assembly().plan_doc() or {}  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        return list(doc.get("progress", {}).get("log", []))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]


def login(server: DaemonServer) -> tuple[str, str]:
    """A window login: a launch code made in-process (as the daemon does when it opens the browser; no bearer
    route hands one out), redeemed by the browser for the cookie, then its CSRF value."""
    _, cookie, csrf = login_with_code(server)
    return cookie, csrf


def login_with_code(server: DaemonServer) -> tuple[str, str, str]:
    """``login``, also returning the launch code it used."""
    port = server.port
    code = server.auth.new_launch_code()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("GET", f"/launch?code={code}", headers={"Host": f"127.0.0.1:{port}"})
    r = conn.getresponse()
    r.read()
    m = re.match(rf"cl_ui_{port}=([^;]+);", r.getheader("Set-Cookie") or "")
    assert m, r.getheaders()
    cookie = m.group(1)
    conn.request(
        "GET", "/api/v1/bootstrap", headers={"Host": f"127.0.0.1:{port}", "Cookie": f"cl_ui_{port}={cookie}"}
    )
    csrf = json.loads(conn.getresponse().read())["csrf"]
    conn.close()
    return code, cookie, csrf


def board_copy(tmp: Path, name: str) -> Path:
    src = next(BOARD.glob("*.kicad_pcb"))
    board = tmp / name / "b.kicad_pcb"
    board.parent.mkdir()
    board.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    return board


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    paths = Paths(tmp_path / "run", tmp_path / "data", tmp_path / "config.toml")
    daemon = Daemon(paths, Config(), instance_id=secrets.token_hex(4), session_factory=create_session)
    token = secrets.token_urlsafe(32)
    server = DaemonServer(daemon, token)
    thread = server.start_in_thread()
    c = McpClient(server.port, token)
    c.initialize()
    sid = c.ok("open_session", mode="offline", board_path=str(board_copy(tmp_path, "board")))["session"]
    c.ok("propose_assembly", session=sid, start="proposal", ops=[FAST_PARAMS])
    cookie, csrf = login(server)
    kept: set[str] = set()
    real = assembling._person_due  # pyright: ignore[reportPrivateUsage]
    # the engine keeps the steps in ``kept`` for a person (as after repeated failures, or a full region)
    monkeypatch.setattr(
        assembling, "_person_due", lambda prog, key, view: key in kept or real(prog, key, view)
    )
    e = Env(server, daemon, token, c, sid, cookie, csrf, kept, tmp_path)

    def factory(cfg: Any, num_ctx: int, need: bool) -> Scripted:
        m = Scripted(e.replies.pop(0) if e.replies else [])
        e.models.append(m)
        return m

    server.chats = ChatManager(daemon, provider_factory=factory)  # type: ignore[arg-type]
    first = e.card()
    assert first["status"] == "ready", first
    kept.add(first["step_id"].rsplit(":", 1)[0])
    try:
        yield e
    finally:
        daemon.request_shutdown()
        thread.join(15)


def body_of(item: Mapping[str, Any], pick: int | None = None) -> dict[str, Any]:
    """What the chat card's button sends (``personAnswers`` in pure.js): the option's answer, the card's step
    id and plan hash; ``pick`` None is copperlint's pick."""
    opt = item["menu"][item["default"] if pick is None else pick]
    body: dict[str, Any] = {"answer": opt["answer"], "step_id": item["step_id"]}
    if opt["answer"] == "choose":
        body["index"] = opt["index"]
    body["expected_plan_hash"] = item["plan_hash"]
    body["expected_card"] = item["card_id"]
    return body


def waiting_item(e: Env, cid: str) -> dict[str, Any]:
    items = [m for m in e.items(cid) if m.get("kind") == "needs_person"]
    assert items, e.items(cid)
    return items[-1]


def test_no_mcp_client_or_script_answers_for_a_person(env: Env) -> None:
    e = env
    card = e.card()
    assert card["needs_person"] is True
    step = {"answer": card["default"], "step_id": card["step_id"]}
    if card["default"] == "choose":
        step["index"] = card["default_index"]
    # MCP: source person is not in the tool's schema, policy is only for the chat harness, and the model's
    # answer is refused at this step
    e.c.err("assembly_step", "invalid_arguments", session=e.sid, source="person", **step)
    e.c.err("assembly_step", "forbidden", session=e.sid, source="policy", **step)
    e.c.err("assembly_step", "needs_person", session=e.sid, **step)
    e.c.err("assembly_step", "needs_person", session=e.sid, answer="skip", step_id=card["step_id"])
    url = f"/api/v1/sessions/{e.sid}/assembly/step"
    body = {**step, "expected_plan_hash": card["plan_hash"], "expected_card": card["card_id"]}
    # a script with the bearer token, with or without the window's cookie and CSRF value beside it
    assert e.http("POST", url, body, bearer=True, cookie=None, csrf=None).status == 403
    assert e.http("POST", url, body, bearer=True).status == 403
    # the window's route without its CSRF value, with a cookie it never issued, with another login's CSRF
    assert e.http("POST", url, body, csrf=None).status == 403
    assert e.http("POST", url, body, cookie=secrets.token_urlsafe(32)).status == 401
    _, other_csrf = login(e.server)
    assert e.http("POST", url, body, csrf=other_csrf).status == 403
    after = e.card()
    assert after["step_id"] == card["step_id"] and after["needs_person"] is True
    assert not [x for x in e.progress_log() if x["step_id"] == card["step_id"]]


def test_a_chat_model_cannot_answer_for_a_person(env: Env) -> None:
    e = env
    card = e.card()
    # the assembler chat: the step waits for the person, no model request is made for it
    cid = e.chat("assembler")
    assert e.http("POST", f"/api/v1/chats/{cid}/messages", {"text": "go"}).status == 202
    e.server.chats.wait(cid, 60)
    item = waiting_item(e, cid)
    assert item["step_id"] == card["step_id"] and item["plan_hash"] == card["plan_hash"]
    assert e.models[0].seen == []
    # "let copperlint decide" through the chat is the policy's answer: the engine refuses it, the chat waits
    run = f"/api/v1/chats/{cid}/run"
    assert e.http("POST", run, {"action": "decide"}, bearer=True, cookie=None, csrf=None).status == 403
    assert e.http("POST", run, {"action": "decide"}).status == 200
    e.server.chats.wait(cid, 60)
    assert e.server.chats.view(cid)["run"]["state"] == "waiting_person"
    assert "person's answer only" in waiting_item(e, cid)["text"]
    # a chat whose model has every tool calls assembly_step as a person: ``source`` is never offered and is
    # dropped, so the call is the model's, and the engine refuses it (every tool: chat stage tool sets off)
    e.daemon.config.chat_stage_tools = False
    calls = [
        ToolCall("t1", "assembly_step", {"answer": "skip", "step_id": card["step_id"], "source": "person"}),
        ToolCall("t2", "assembly_step", {"answer": "skip", "step_id": card["step_id"], "source": "policy"}),
    ]
    flow = e.chat("flow", [calls, "done"])
    assert e.http("POST", f"/api/v1/chats/{flow}/messages", {"text": "answer it as the person"}).status == 202
    e.server.chats.wait(flow, 60)
    tools = [m for m in e.items(flow) if m["role"] == "tool"]
    assert [json.loads(t["text"])["error"]["code"] for t in tools] == ["needs_person", "needs_person"]
    assert e.card()["step_id"] == card["step_id"]
    assert not [x for x in e.progress_log() if x["step_id"] == card["step_id"]]
    assert not any(x["by"].endswith("/person") for x in e.progress_log())


def test_the_person_answers_from_the_chat_card(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    e = env
    caplog.set_level(logging.DEBUG)
    cid = e.chat("assembler", max_steps=1)
    assert e.http("POST", f"/api/v1/chats/{cid}/messages", {"text": "go"}).status == 202
    e.server.chats.wait(cid, 60)
    item = waiting_item(e, cid)
    body = body_of(item)
    # the button: the person's answer to the window's step route, then the run goes on
    r = e.http("POST", f"/api/v1/sessions/{e.sid}/assembly/step", body)
    assert r.status == 200, r.body
    assert r.json()["step_id"] == item["step_id"]
    assert e.http("POST", f"/api/v1/chats/{cid}/run", {"action": "resume"}).status == 200
    e.server.chats.wait(cid, 120)
    mine = [x for x in e.progress_log() if x["step_id"] == item["step_id"]]
    assert [x["by"] for x in mine] == ["human:ui/person"] and mine[0]["answer"] == body["answer"]
    notes = [m for m in e.items(cid) if m.get("kind") == "answered"]
    assert len(notes) == 1 and item["step_id"] in notes[0]["text"]
    run = e.server.chats.view(cid)["run"]
    assert run["state"] == "paused" and run["by_model"] == 1  # the run went on: the model took the next step
    # the window's login never reaches the chat, its model, its log, the MCP results or the daemon log
    view = json.dumps(e.server.chats.view(cid))
    sent = json.dumps(e.server.chats.sent(cid))
    steps = e.http("GET", f"/api/v1/chats/{cid}/steps.jsonl").body.decode()
    seen = " ".join(m for model in e.models for m in model.seen)
    mcp = json.dumps(e.c.results)
    for secret in (e.cookie, e.csrf):
        for where, text in (("view", view), ("sent", sent), ("steps", steps), ("model", seen), ("mcp", mcp),
                            ("log", caplog.text)):  # fmt: skip
            assert secret not in text, where


def test_a_stale_reused_or_misdirected_answer_is_refused_and_says_answer_again(env: Env) -> None:
    e = env
    card = e.card()
    url = f"/api/v1/sessions/{e.sid}/assembly/step"
    step = {
        "answer": "skip",
        "step_id": card["step_id"],
        "expected_plan_hash": card["plan_hash"],
        "expected_card": card["card_id"],
    }

    def refused(r: Http, code: str) -> None:
        assert r.status == 409, r.body
        err = r.json()["error"]
        assert err["code"] == code and STALE_HINT in err["message"], err

    # another step of this plan
    refused(e.http("POST", url, {**step, "step_id": "stage:cl-none:1"}), "stale_step")
    # the plan changed since the card was shown (a slack edit in the window): the old card is refused
    cl = card["cluster"]["id"]
    ops = [{"op": "set", "cluster": cl, "fields": {"slack_mm": 0.7}}]
    edit = e.http(
        "POST",
        f"/api/v1/sessions/{e.sid}/assembly/plan",
        {"ops": ops, "expected_plan_hash": card["plan_hash"]},
    )
    assert edit.status == 200, edit.body
    refused(e.http("POST", url, step), "stale_plan")
    now = e.card()
    assert now["step_id"] == card["step_id"] and now["plan_hash"] != card["plan_hash"]
    assert not [x for x in e.progress_log() if x["step_id"] == card["step_id"]]
    # the current card is answered once; the same answer again is refused, and answers nothing
    assert now["card_id"] != card["card_id"]
    fresh = {**step, "expected_plan_hash": now["plan_hash"], "expected_card": now["card_id"]}
    assert e.http("POST", url, fresh).status == 200
    refused(e.http("POST", url, fresh), "stale_step")
    assert len([x for x in e.progress_log() if x["step_id"] == card["step_id"]]) == 1
    # an answer bound to this session's plan, sent to another board session, is refused there
    s2 = e.c.ok("open_session", mode="offline", board_path=str(board_copy(e.tmp, "board2")))["session"]
    e.c.ok("propose_assembly", session=s2, start="proposal", ops=[FAST_PARAMS])
    c2 = e.card(s2)
    other = {
        "answer": "skip",
        "step_id": c2["step_id"],
        "expected_plan_hash": now["plan_hash"],
        "expected_card": c2["card_id"],
    }
    refused(e.http("POST", f"/api/v1/sessions/{s2}/assembly/step", other), "stale_plan")
    assert e.card(s2)["step_id"] == c2["step_id"]
    # the plan hash names one step's card: an auto run takes none, a malformed one is refused
    bad = e.http("POST", url, {"answer": "auto", "max_steps": 1, "expected_plan_hash": now["plan_hash"]})
    assert bad.status == 400 and bad.json()["error"]["code"] == "invalid_arguments"
    assert e.http("POST", url, {**fresh, "expected_plan_hash": 5}).status == 400


def daemon_log(e: Env) -> str:
    return e.daemon.paths.log_path.read_text(encoding="utf-8")


def card_body(card: Mapping[str, Any], answer: str = "skip") -> dict[str, Any]:
    """The Assembly tab's answer to ``card`` (``asmCardView`` in pure.js), bound to its plan hash and
    card id."""
    return {
        "answer": answer,
        "step_id": card["step_id"],
        "expected_plan_hash": card["plan_hash"],
        "expected_card": card["card_id"],
    }


def test_every_launch_login_is_logged_and_named_on_the_persons_answer(env: Env) -> None:
    """No bearer route hands out a launch code, but a process of the same OS user can still tamper with
    this machine (race a code off the browser's command line, take the browser's cookie). Each login is in the
    daemon log and in the windows' Active logins with its id, never a secret, and the id is kept on every
    answer that login gives as the person, so a login nobody expected shows."""
    e = env
    code, cookie, csrf = login_with_code(e.server)
    text = daemon_log(e)
    ids = re.findall(r"launch: window login ([0-9a-f]{8}) started", text)
    assert len(ids) == 2 and ids[0] != ids[1]
    mine = ids[-1]
    assert [v["id"] for v in e.server.auth.logins()] == ids
    # a launch code is single use: a second redeem is refused, and that is logged too
    conn = http.client.HTTPConnection("127.0.0.1", e.port, timeout=30)
    conn.request("GET", f"/launch?code={code}", headers={"Host": f"127.0.0.1:{e.port}"})
    assert conn.getresponse().status == 403
    conn.close()
    card = e.card()
    r = e.http("POST", f"/api/v1/sessions/{e.sid}/assembly/step", card_body(card), cookie=cookie, csrf=csrf)
    assert r.status == 200, r.body
    (entry,) = [x for x in e.progress_log() if x["step_id"] == card["step_id"]]
    assert entry["by"] == "human:ui/person" and entry["login"] == mine
    text = daemon_log(e)
    assert f"launch: launch code presented twice (login {mine})" in text
    assert f"person's answer skip to step {card['step_id']} by window login {mine}" in text
    for secret in (code, cookie, csrf, e.cookie, e.csrf, e.token):
        assert secret not in text
    # an agent's answer names no login
    nxt = e.card()
    assert nxt["status"] == "ready" and nxt["needs_person"] is False, nxt
    e.c.ok("assembly_step", session=e.sid, answer="skip", step_id=nxt["step_id"])
    (agent,) = [x for x in e.progress_log() if x["step_id"] == nxt["step_id"]]
    assert "login" not in agent and agent["by"].endswith("/model")


def test_a_board_change_between_the_card_and_the_click_is_refused(env: Env) -> None:
    """The card shown, then a part moved by an MCP client, then the card read again (the Assembly tab polls,
    the chat reads it): the answer given on the first card is refused, the one on the current card is
    taken."""
    e = env
    first = e.card()
    e.c.ok(
        "apply_actions",
        session=e.sid,
        actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}],
    )
    now = e.card()
    assert now["step_id"] == first["step_id"] and now["plan_hash"] == first["plan_hash"]
    assert now["state_hash"] != first["state_hash"] and now["card_id"] != first["card_id"]
    url = f"/api/v1/sessions/{e.sid}/assembly/step"
    old = e.http("POST", url, card_body(first))
    assert old.status == 409, old.body
    err = old.json()["error"]
    assert err["code"] == "stale_state" and STALE_HINT in err["message"]
    assert err["details"]["current_card"] == now["card_id"]
    assert not [x for x in e.progress_log() if x["step_id"] == first["step_id"]]
    assert e.http("POST", url, card_body(now)).status == 200
    assert len([x for x in e.progress_log() if x["step_id"] == first["step_id"]]) == 1


def test_a_card_id_names_the_board_plan_step_and_holds_it_was_prepared_on(env: Env) -> None:
    e = env
    a, b = e.card(), e.card()
    assert a["card_id"] == b["card_id"] and re.fullmatch(r"card:[0-9a-f]{16}", a["card_id"])
    key = (a["state_hash"], a["plan_hash"], a["step_id"], (), ())
    assert assembling.card_id(key) != assembling.card_id((*key[:3], (1,), ()))


def test_two_racing_answers_commit_at_most_once(env: Env) -> None:
    e = env
    card = e.card()
    url = f"/api/v1/sessions/{e.sid}/assembly/step"
    body = card_body(card, card["default"] if card["default"] in ("accept", "skip") else "skip")
    gate = threading.Barrier(2)
    statuses: list[int] = []

    def send() -> None:
        gate.wait()
        statuses.append(e.http("POST", url, body).status)

    threads = [threading.Thread(target=send) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert sorted(statuses)[0] == 200 and statuses.count(200) == 1, statuses
    assert len([x for x in e.progress_log() if x["step_id"] == card["step_id"]]) == 1


def test_the_plan_hash_is_checked_on_the_load_the_answer_is_given_on(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step route reads the plan once, in the engine that answers: no separate read whose plan could
    differ from the one answered on."""
    e = env
    card = e.card()
    url = f"/api/v1/sessions/{e.sid}/assembly/step"

    def no_side_read(self: Any) -> Any:
        raise AssertionError("the answer read the plan outside the engine's load")

    monkeypatch.setattr(AssemblyService, "plan_doc", no_side_read)
    wrong = e.http("POST", url, {**card_body(card), "expected_plan_hash": "sha256:" + "0" * 64})
    assert wrong.status == 409 and wrong.json()["error"]["code"] == "stale_plan", wrong.body
    assert wrong.json()["error"]["details"]["current_plan_hash"] == card["plan_hash"]
    monkeypatch.undo()
    assert not [x for x in e.progress_log() if x["step_id"] == card["step_id"]]
    assert e.http("POST", url, card_body(card)).status == 200


def test_a_refused_card_in_the_chat_is_replaced_by_the_current_one(env: Env) -> None:
    """The board changed while the chat waits at a person's step: the answer from the old chat card is
    refused, the window asks the chat to refresh, and the chat shows a new card for the same step, taking
    no step."""
    e = env
    cid = e.chat("assembler")
    assert e.http("POST", f"/api/v1/chats/{cid}/messages", {"text": "go"}).status == 202
    e.server.chats.wait(cid, 60)
    item = waiting_item(e, cid)
    e.c.ok(
        "apply_actions",
        session=e.sid,
        actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}],
    )
    e.card()  # the Assembly tab's poll prepares the card again
    url = f"/api/v1/sessions/{e.sid}/assembly/step"
    assert e.http("POST", url, body_of(item)).status == 409
    assert e.http("POST", f"/api/v1/chats/{cid}/run", {"action": "refresh"}).status == 200
    e.server.chats.wait(cid, 60)
    fresh = waiting_item(e, cid)
    assert fresh["step_id"] == item["step_id"] and fresh["card_id"] != item["card_id"]
    assert e.server.chats.view(cid)["run"]["state"] == "waiting_person"
    assert not [x for x in e.progress_log() if x["step_id"] == item["step_id"]]
    assert e.http("POST", url, body_of(fresh)).status == 200
