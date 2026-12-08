"""A chat waits for its placer and DRC jobs itself: no model request per poll, progress for the person,
the time cap, Stop and cancel, the egress ledger. A fake tool caller stands in for the job tools; the
providers are scripted. No network."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import MakeEnv
from test_chat_panel import Setup, reply, tools_of

from copperlint.chat.manager import Budgets, ChatManager, ChatSettings
from copperlint.daemon.errors import ServiceError
from copperlint.mcp.tools import McpSession, ToolEnv, call_tool

JsonDict = dict[str, Any]


class FakeJobs:
    """Stands in for ``call_tool`` on the job tools; every other tool is the real one."""

    def __init__(self, slices: int = 3, tick: float = 5.0) -> None:
        self.now = 1000.0
        self.slices = slices
        self.tick = tick
        self.calls: list[tuple[str, JsonDict]] = []
        self.status = "running"
        self.polls = 0
        self.on_poll: Any = None

    def clock(self) -> float:
        return self.now

    def view(self) -> JsonDict:
        out: JsonDict = {"job": "job-1", "kind": "place", "status": self.status}
        if self.status == "running":
            out["progress"] = {"stage": "initial", "stage_index": 2, "stages": 5, "elapsed_s": self.polls * 5}
        else:
            out["result"] = {"applied": self.status == "done"}
        return out

    def __call__(self, env: ToolEnv, ms: McpSession, name: str, args: JsonDict) -> tuple[JsonDict, bool]:
        if name in ("run_placer", "run_drc"):
            self.calls.append((name, dict(args)))
            return {
                "session": args["session"],
                "job": "job-1",
                **({"time_cap_s": args.get("time_cap_s")}),
            }, False
        if name == "get_job":
            self.calls.append((name, dict(args)))
            self.polls += 1
            self.now += self.tick
            if self.on_poll:
                self.on_poll(self.polls)
            if self.polls >= self.slices and self.status == "running":
                self.status = "done"
            return self.view(), False
        if name == "cancel_job":
            self.calls.append((name, dict(args)))
            if self.status == "running":
                self.status = "cancelled"
            return self.view(), False
        return call_tool(env, ms, name, args)


def setup(env: Any, steps: list[Any], jobs: FakeJobs, **budgets: Any) -> Setup:
    s = Setup(env, steps)
    s.chats = ChatManager(
        env.daemon,
        provider_factory=lambda cfg, n, need: s.provider,
        budgets=Budgets(**{"rounds": 6, **budgets}),
        clock=jobs.clock,
        tool_caller=jobs,
    )
    env.server.chats = s.chats
    return s


def names(jobs: FakeJobs) -> list[str]:
    return [n for n, _ in jobs.calls]


def test_the_harness_waits_for_the_job_and_the_model_makes_two_requests(make_env: MakeEnv) -> None:
    jobs = FakeJobs()
    s = setup(make_env(), [reply("", ("run_placer", {})), reply("Placed.")], jobs, wall_s=10.0)
    cid = s.start()
    items = s.say(cid, "Run the placer, then report")
    assert len(s.provider.seen) == 2  # no model request between the launch and the end of the job
    assert names(jobs) == ["run_placer", "get_job", "get_job", "get_job"]
    assert all(a["wait_s"] == 5 and a["job"] == "job-1" for n, a in jobs.calls if n == "get_job")
    ((_, out),) = tools_of(items)
    assert out["job_final"]["status"] == "done" and out["job"] == "job-1"
    assert items[-1]["text"] == "Placed."
    # 15 s of waiting is not charged to the message's 10 s of wall time
    assert not any("time budget" in m["text"] for m in items if m["role"] == "notice")
    line = [m for m in items if m.get("kind") == "job"]
    assert (
        len(line) == 1 and line[0]["status"] == "done" and line[0]["text"].startswith("job-1 (place): done")
    )
    view = s.chats.view(cid)
    assert view["jobs"] == [{"job": "job-1", "kind": "place", "status": "done"}]


def test_run_drc_is_waited_for_too(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=1)
    s = setup(make_env(), [reply("", ("run_drc", {})), reply("DRC clean.")], jobs)
    items = s.say(s.start(), "Run DRC")
    assert len(s.provider.seen) == 2
    ((_, out),) = tools_of(items)
    assert out["job_final"]["status"] == "done"


def test_run_placer_gets_the_chats_time_cap(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=1)
    steps = [
        reply("", ("run_placer", {})),
        reply("", ("run_placer", {"time_cap_s": 30})),
        reply("", ("run_placer", {"time_cap_s": 900})),
        reply("ok"),
    ]
    s = setup(make_env(), steps, jobs)
    items = s.say(s.start(), "go")
    launches = [a for n, a in jobs.calls if n == "run_placer"]
    assert [a["time_cap_s"] for a in launches] == [120, 30, 120]
    outs = [o for _, o in tools_of(items)]
    assert "note" not in outs[0] and "note" not in outs[1]
    assert outs[2]["note"] == "time_cap_s lowered to 120 by the chat setting"


def test_the_cap_setting_is_used_and_checked(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=1)
    s = setup(make_env(), [reply("", ("run_placer", {"time_cap_s": 300})), reply("ok")], jobs)
    s.say(s.start(job_cap_s=45), "go")
    assert [a["time_cap_s"] for n, a in jobs.calls if n == "run_placer"] == [45]
    for bad in (9, 601, True, "x"):
        with pytest.raises(ServiceError) as ei:
            ChatSettings.parse({"provider": "ollama", "model": "m", "job_cap_s": bad})
        assert ei.value.code == "invalid_arguments"
    assert ChatSettings.parse({"provider": "ollama", "model": "m"}).job_cap_s == 120
    with pytest.raises(ServiceError):
        ChatSettings.parse({"provider": "ollama", "model": "m", "think": "no"})
    assert ChatSettings.parse({"provider": "ollama", "model": "m", "think": False}).think is False


def test_a_model_get_job_on_a_final_job_answers_at_once(make_env: MakeEnv) -> None:
    jobs = FakeJobs()
    steps = [
        reply("", ("run_placer", {})),
        reply("", ("get_job", {"job": "job-1", "wait_s": 60})),
        reply("x"),
    ]
    s = setup(make_env(), steps, jobs)
    items = s.say(s.start(), "go")
    assert names(jobs).count("get_job") == 3  # only the harness polled
    outs = tools_of(items)
    assert outs[1][1]["status"] == "done" and "already waited" in outs[1][1]["note"]
    assert len(s.provider.seen) == 3


def test_a_running_job_is_waited_for_when_the_wait_limit_ends_first(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=99)
    steps = [reply("", ("run_placer", {})), reply("", ("get_job", {"job": "job-1"})), reply("x")]
    s = setup(make_env(), steps, jobs, job_wall_s=10.0)
    items = s.say(s.start(), "go")
    (_, first), (_, second) = tools_of(items)
    assert first["job_running"]["note"] == "still running; cancel_job stops it"
    assert first["job_running"]["waited_s"] == 10.0
    assert second["status"] == "running" and second["note"] == "still running; cancel_job stops it"
    assert (
        names(jobs).count("get_job") == 2
    )  # the budget of 10 s is spent: no more waiting for the model's ask


def test_stop_during_the_wait_ends_the_turn_within_a_slice_and_cancels_the_job(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=99)
    s = setup(make_env(), [reply("", ("run_placer", {})), reply("never")], jobs)
    cid = s.start()
    jobs.on_poll = lambda n: s.chats.stop(cid) if n == 2 else None
    t0 = jobs.now
    items = s.say(cid, "go")
    assert jobs.now - t0 <= 5 * 2 + 1  # two slices, then Stop is seen
    assert names(jobs).count("get_job") == 2 and names(jobs)[-1] == "cancel_job"
    assert len(s.provider.seen) == 1
    ((_, out),) = tools_of(items)
    assert out["job_final"]["status"] == "cancelled" and "stopped by the person" in out["job_final"]["note"]
    assert items[-1]["text"] == "Stopped. job-1 was cancelled; nothing was applied."
    assert s.chats.view(cid)["jobs"][0]["status"] == "cancelled"


def test_the_person_cancels_a_job_of_the_chat_and_only_of_the_chat(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=99)
    s = setup(make_env(), [reply("", ("run_placer", {})), reply("ok")], jobs, job_wall_s=5.0)
    cid = s.start()
    s.say(cid, "go")
    with pytest.raises(ServiceError) as ei:
        s.chats.cancel_job(cid, "job-9")
    assert ei.value.code == "unknown_job"
    out = s.chats.cancel_job(cid, "job-1")
    assert out["view"]["status"] == "cancelled"
    assert s.chats.view(cid)["items"][-1]["text"] == "You cancelled job-1; nothing was applied."
    n = len(names(jobs))
    s.chats.cancel_job(cid, "job-1")  # already final: no second notice
    assert names(jobs)[n:] == ["cancel_job"] and s.chats.view(cid)["items"][-1]["text"].startswith(
        "You cancelled"
    )


def test_egress_ledger_counts_every_request_and_never_holds_the_key(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=1)
    s = setup(make_env(), [reply("", ("run_placer", {})), reply("ok")], jobs)
    cid = s.start(api_key="sk-secret-123")
    s.say(cid, "go")
    view = s.chats.view(cid)
    eg = view["egress"]
    assert eg["requests"] == 2 and eg["tokens_in"] == 20 and eg["tokens_out"] == 10
    assert eg["endpoint"] == "http://127.0.0.1:11434" and eg["transport"] == "local"
    sent = s.chats.sent(cid)
    assert eg["bytes"] == sum(r["bytes"] for r in sent["requests"]) > 0
    assert sent["egress"] == eg and "sk-secret-123" not in str(sent) + str(view)
    assert s.chats.sent(cid, step="nope")["requests"] == []


def test_the_job_line_gets_a_closing_notice_when_the_job_ends(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=2)
    s = setup(make_env(), [reply("", ("run_placer", {})), reply("ok")], jobs)
    items = s.say(s.start(), "go")
    ends = [m for m in items if m.get("kind") == "job_end"]
    assert len(ends) == 1 and ends[0]["job"] == "job-1" and ends[0]["status"] == "done"
    assert ends[0]["text"] == "job-1 (place): done"
    # the window fetches only items it has not seen: the closing notice is after the line it closes
    line = next(m for m in items if m.get("kind") == "job")
    assert ends[0]["n"] > line["n"]


def test_a_cancelled_job_and_a_capped_job_are_closed_with_their_state(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=99)
    s = setup(make_env(), [reply("", ("run_placer", {})), reply("ok")], jobs, job_wall_s=5.0)
    cid = s.start()
    s.say(cid, "go")
    s.chats.cancel_job(cid, "job-1")
    ends = [m for m in s.chats.view(cid)["items"] if m.get("kind") == "job_end"]
    assert [(e["status"], e["text"]) for e in ends] == [("cancelled", "job-1 (place): cancelled")]
    from copperlint.chat.jobs import final_text

    capped = {"status": "done", "result": {"time_capped": True}}
    assert final_text("job-2", "place", capped) == "job-2 (place): done, stopped at the time cap"


def test_the_cancel_route_and_the_stop_text_of_a_drc_job(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=99)
    s = setup(make_env(), [reply("", ("run_placer", {})), reply("ok")], jobs, job_wall_s=5.0)
    cid = s.start()
    s.say(cid, "go")
    status, out = s.api("POST", f"/api/v1/chats/{cid}/jobs/job-9/cancel")
    assert status == 404 and out["error"]["code"] == "unknown_job"
    status, out = s.api("POST", f"/api/v1/chats/{cid}/jobs/job-1/cancel")
    assert status == 200 and out["view"]["status"] == "cancelled"

    jobs2 = FakeJobs(slices=99)
    s2 = setup(make_env(), [reply("", ("run_drc", {})), reply("never")], jobs2)
    cid2 = s2.start()
    jobs2.on_poll = lambda n: s2.chats.stop(cid2) if n == 1 else None
    items = s2.say(cid2, "go")
    text = items[-1]["text"]
    assert "cannot be cancelled" in text and "applies" not in text


def test_every_request_is_counted_also_a_refused_one_and_one_that_failed(make_env: MakeEnv) -> None:
    jobs = FakeJobs(slices=1)
    s = setup(make_env(), [reply("hello")], jobs)
    first = {"url": "u", "headers": [], "body": {"think": False}, "bytes": 40}
    second = {"url": "u", "headers": [], "body": {}, "bytes": 25}
    queue = [[first, second]]
    s.provider.drain_attempts = lambda: queue.pop(0) if queue else []  # type: ignore[attr-defined]
    cid = s.start()
    s.say(cid, "hi")
    eg = s.chats.view(cid)["egress"]
    sent = s.chats.sent(cid)["requests"]
    assert eg["requests"] == 2 and eg["bytes"] == 65 and len(sent) == 2
    assert [r["bytes"] for r in sent] == [40, 25] and eg["tokens_in"] == 10


def test_a_cancelled_assembly_job_says_its_steps_stay(make_env: MakeEnv) -> None:
    from copperlint.chat.jobs import JobRecord, cancelled_effect

    assert cancelled_effect("place", {}) == "nothing was applied"
    assert "stay on the board" in cancelled_effect("assembly", {})
    assert cancelled_effect("assembly", {"result": {"steps": 7}}).startswith("7 steps were already committed")
    jobs = FakeJobs(slices=99)
    s = setup(make_env(), [], jobs)
    cid = s.start()
    chat = s.chats.get(cid)
    chat.jobs["job-1"] = JobRecord(
        "job-1", "assembly", "assembly_step", {"job": "job-1", "status": "running"}
    )
    s.chats.cancel_job(cid, "job-1")
    text = s.chats.view(cid)["items"][-1]["text"]
    assert "nothing was applied" not in text and "stay on the board" in text


def test_stop_while_waiting_for_a_job_the_chat_does_not_own_cancels_nothing() -> None:
    from copperlint.chat.jobs import JobRecord, JobWaiter

    calls: list[str] = []

    def call(tool: str, args: JsonDict) -> tuple[JsonDict, bool]:
        calls.append(tool)
        return {"job": args["job"], "status": "running"}, False

    def waiter() -> JobWaiter:
        return JobWaiter(
            call, lambda: 0.0, stopped=lambda: True, progress=lambda r: None,
            budget_left=lambda: 100.0, spent=lambda dt: None,
        )  # fmt: skip

    rec = JobRecord("job-7", "assembly", "assembly_step", {"job": "job-7", "status": "running"})
    view = waiter().wait(rec, own=False)
    assert calls == [] and view["status"] == "running" and not rec.stopped
    waiter().wait(rec, own=True)
    assert calls == ["cancel_job"] and rec.stopped
