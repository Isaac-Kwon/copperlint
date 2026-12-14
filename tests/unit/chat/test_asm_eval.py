"""The evaluation harness against fake providers. No network, no board, no daemon."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from copperlint.chat import asm_eval as ev
from copperlint.chat import asm_prompt as ap
from copperlint.chat.decisions import Decision, DecisionsChat
from copperlint.chat.providers import ChatReply
from copperlint.placer_agent.providers import ProviderConfig, ProviderError

from .asm_cards import fill_card, floor_card, stage_card, steps_lines

SCHEMAS = Path(__file__).resolve().parents[3] / "schemas"
JsonDict = dict[str, Any]


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        self.t += 0.1
        return self.t


def _write(tmp_path: Path, cards: Sequence[JsonDict]) -> Path:
    p = tmp_path / "steps.jsonl"
    p.write_text(steps_lines(list(cards)), encoding="utf-8")
    return p


def _replies(tmp_path: Path, replies: list[str]) -> Path:
    p = tmp_path / "replies.json"
    p.write_text(json.dumps(replies), encoding="utf-8")
    return p


CARDS = [stage_card(), stage_card(hard=2), floor_card(n_cands=3), fill_card()]
# defaults: 0 (accept), 1 (retry), 1 (candidate 1), 0 (accept)


def _load(tmp_path: Path) -> list[JsonDict]:
    return ev.load_steps(_write(tmp_path, CARDS))[1]


def test_replay_exact_metrics(tmp_path: Path) -> None:
    steps = _load(tmp_path)
    mock = ev.MockChat(
        ['{"choose": [0]}', "garbage", '{"choose": [1]}', '{"choose": "stop"}', '{"choose": [1]}']
    )
    res = ev.replay(steps, mock, clock=Clock())
    m = res["metrics"]
    assert (m["steps"], m["requests"], mock.calls) == (4, 5, 5)
    assert m["invalid_first_rate"] == 0.25
    assert m["invalid_final_rate"] == 0.0
    assert m["abstain_rate"] == 0.25
    assert m["agree_default_rate"] == 0.75  # step 4 chose retry, the default is accept
    assert m["no_worse_rate"] == 0.75
    assert m["over_budget"] == 0
    assert m["latency_ms_p50"] == 100 and m["latency_ms_p95"] == 200  # step 2 took two requests
    assert m["tokens_in_max"] > m["tokens_in_mean"] > 0
    assert res["by_phase"]["stage"]["steps"] == 2
    assert res["by_phase"]["fill"]["no_worse_rate"] == 0.0
    assert res["gates"]["passed"] is False


def test_invalid_twice_falls_back_to_default(tmp_path: Path) -> None:
    steps = _load(tmp_path)[:1]
    mock = ev.MockChat(["nope", "still nope"])
    res = ev.replay(steps, mock, clock=Clock(), per_step=True)
    assert res["metrics"]["invalid_final_rate"] == 1.0
    assert res["metrics"]["agree_default_rate"] == 1.0
    assert res["per_step"][0]["by"] == "policy:invalid"


def test_result_hash_is_stable_and_ignores_latency(tmp_path: Path) -> None:
    steps = _load(tmp_path)
    replies = ['{"choose": [0]}', '{"choose": [1]}', '{"choose": [1]}', '{"choose": [0]}']
    a = ev.replay(steps, ev.MockChat(replies), clock=Clock())
    slow = Clock()
    slow.t = 50.0
    b = ev.replay(steps, ev.MockChat(replies), clock=slow)
    assert a["result_hash"] == b["result_hash"] == ev.result_hash(a)
    assert a["metrics"]["latency_ms_p50"] == b["metrics"]["latency_ms_p50"]
    c = ev.replay(steps, ev.MockChat(['{"choose": [1]}'] * 4), clock=Clock())
    assert c["result_hash"] != a["result_hash"]


def test_repeat_limit_and_over_budget(tmp_path: Path) -> None:
    steps = _load(tmp_path)
    res = ev.replay(steps, ev.MockChat(), repeat=2, limit=2, clock=Clock())
    assert res["metrics"]["steps"] == 4 and res["metrics"]["requests"] == 4
    tiny = ev.replay(steps, ev.MockChat(), num_ctx=600, clock=Clock())
    assert tiny["metrics"]["over_budget"] == 4 and tiny["metrics"]["requests"] == 0


def test_blocked_cards_are_skipped() -> None:
    blocked = {**stage_card(), "blocked": "held"}
    steps = [{"kind": "step", "step_id": "x", "card": blocked}]
    res = ev.replay(steps, ev.MockChat(), clock=Clock())
    assert res["metrics"]["steps"] == 0 and res["metrics"]["blocked_skipped"] == 1


def test_no_worse_rules() -> None:
    from copperlint.chat import asm_prompt as ap

    floor = floor_card(n_cands=4, first_ok=1)  # candidate 0 has new HARD, 1..3 are clean
    menu = ap.build_menu(floor)
    assert ev.no_worse(floor, menu, 1, 1)
    assert not ev.no_worse(floor, menu, 0, 1)  # the candidate with new HARD is worse
    # soft is -1.2 + i: a lower soft is better, so candidate 1 is no worse than candidate 2
    assert ev.no_worse(floor, menu, 1, 2) and not ev.no_worse(floor, menu, 2, 1)
    stage = stage_card(hard=2)
    smenu = ap.build_menu(stage)
    assert ev.no_worse(stage, smenu, 2, 1)  # split instead of retry: not accept while HARD > 0
    assert not ev.no_worse(stage, smenu, 0, 1)  # accepting a cluster with HARD
    ok = stage_card()
    assert not ev.no_worse(ok, ap.build_menu(ok), 1, 0)
    fill = ap.build_menu(fill_card())
    assert not ev.no_worse(fill_card(), fill, 2, 0)


def test_as_recorded_and_agree_recorded(tmp_path: Path) -> None:
    text = steps_lines(CARDS[:1]).splitlines()
    step = json.loads(text[1])
    step["answer"] = 0
    step["sent_text"] = "custom text"
    p = tmp_path / "s.jsonl"
    p.write_text(text[0] + "\n" + json.dumps(step) + "\n", encoding="utf-8")
    steps = ev.load_steps(p)[1]
    seen: list[str] = []

    class Spy(ev.MockChat):
        def chat(
            self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
        ) -> ChatReply:
            seen.append(str(messages[0]["text"]))
            return super().chat(system, messages, tools, max_tokens)

    res = ev.replay(steps, Spy(), as_recorded=True, clock=Clock())
    assert seen == ["custom text"]
    assert res["metrics"]["agree_recorded_rate"] == 1.0


def test_provider_error_after_first_request_is_counted(tmp_path: Path) -> None:
    steps = _load(tmp_path)[:2]

    class Flaky(ev.MockChat):
        def chat(
            self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
        ) -> ChatReply:
            if self.calls:
                raise ProviderError("down")
            return super().chat(system, messages, tools, max_tokens)

    res = ev.replay(steps, Flaky(), clock=Clock())
    assert res["metrics"]["provider_errors"] == 1
    with pytest.raises(ev.Unreachable):
        ev.replay(steps, _Dead(), clock=Clock())


class _Dead(ev.MockChat):
    def chat(
        self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
    ) -> ChatReply:
        raise ProviderError("refused")


def test_cli_gate_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    steps = _write(tmp_path, [stage_card(), fill_card()])
    good = _replies(tmp_path, ['{"choose": [0]}', '{"choose": [0]}'])
    base = ["replay", str(steps), "--provider", "mock", "--mock-replies"]
    assert ev.main([*base, str(good), "--gate"]) == 0
    out = tmp_path / "result.json"
    assert ev.main([*base, str(good), "--out", str(out), "--per-step"]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    jsonschema.validate(doc, json.loads((SCHEMAS / "assembly-eval.schema.json").read_text(encoding="utf-8")))
    assert doc["steps_file"]["steps"] == 2 and doc["result_hash"] == ev.result_hash(doc)
    bad = _replies(tmp_path, ["x"] * 4)
    assert ev.main([*base, str(bad)]) == 0
    assert ev.main([*base, str(bad), "--gate"]) == 4
    assert "Sending 2 step cards" in capsys.readouterr().err


def test_cli_usage_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    steps = _write(tmp_path, CARDS)
    assert ev.main(["replay", str(tmp_path / "missing.jsonl"), "--provider", "mock"]) == 2
    assert ev.main(["replay", str(steps)]) == 2  # --provider is required
    assert ev.main(["replay", str(steps), "--provider", "ollama"]) == 2  # no endpoint
    (tmp_path / "bad.jsonl").write_text('{"kind": "step", "step_id": "x"}\n', encoding="utf-8")
    assert ev.main(["replay", str(tmp_path / "bad.jsonl"), "--provider", "mock"]) == 2
    assert "needs a card" in capsys.readouterr().err


def test_plain_http_lan_needs_the_flag_and_disclosure_comes_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = _write(tmp_path, [stage_card()])
    lan = [
        "replay",
        str(steps),
        "--provider",
        "ollama",
        "--endpoint",
        "http://192.168.1.20:11434",
        "--model",
        "m",
    ]
    assert ev.main(lan) == 2
    err = capsys.readouterr().err
    assert "plain http" in err and "Sending" not in err
    heard: list[str] = []

    class Spy(ev.MockChat):
        transport = "http"
        endpoint = "http://192.168.1.20:11434"

        def chat(
            self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
        ) -> ChatReply:
            heard.append(capsys.readouterr().err)
            return super().chat(system, messages, tools, max_tokens)

    monkeypatch.setattr(ev, "build_provider", lambda args: Spy())  # pyright: ignore[reportUnknownLambdaType]
    assert ev.main([*lan, "--allow-http"]) == 0
    assert "Sending 1 step cards (about " in heard[0] and "(http)" in heard[0]


def test_cli_unreachable_is_exit_3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    steps = _write(tmp_path, [stage_card()])
    monkeypatch.setattr(ev, "build_provider", lambda args: _Dead())  # pyright: ignore[reportUnknownLambdaType]
    assert ev.main(["replay", str(steps), "--provider", "mock"]) == 3


def test_sent_log_has_no_key_and_holds_what_was_sent(tmp_path: Path) -> None:
    steps = _write(tmp_path, [stage_card()])
    log = tmp_path / "sent.jsonl"
    assert ev.main(["replay", str(steps), "--provider", "mock", "--sent-log", str(log)]) == 0
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert rec["step_id"] == "st:cl-3f9a0c2d1e:1" and rec["messages"][0]["role"] == "user"
    assert "Step 12 of 87" in rec["messages"][0]["text"]


def test_record_is_a_stub(capsys: pytest.CaptureFixture[str]) -> None:
    assert ev.main(["record", "board.kicad_pcb", "--out", "x.jsonl"]) == 2
    assert "assembly runner" in capsys.readouterr().err


def test_no_daemon_bridge_or_kicad_imports() -> None:
    code = (
        "import sys, copperlint.chat.asm_eval\n"
        "bad = [m for m in sys.modules if m.startswith(('kipy', 'copperlint.bridge', 'copperlint.mcp', "
        "'copperlint.chat.manager', 'copperlint.daemon.service', 'copperlint.dashboard', 'copperlint.io'))]\n"
        "print(bad)\n"
    )
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_schemas_validate_examples_and_reject_a_step_without_card() -> None:
    steps_schema = json.loads((SCHEMAS / "assembly-steps.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(steps_schema)
    lines = (SCHEMAS / "examples" / "assembly-steps.example.jsonl").read_text(encoding="utf-8").splitlines()
    docs = [json.loads(ln) for ln in lines]
    assert docs[0]["kind"] == "header" and len(docs) > 2
    for d in docs:
        jsonschema.validate(d, steps_schema)
    no_card = {k: v for k, v in docs[1].items() if k != "card"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(no_card, steps_schema)
    bad_header = copy.deepcopy(docs[0])
    bad_header["schema"] = "copperlint/assembly-steps@1"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_header, steps_schema)
    eval_schema = json.loads((SCHEMAS / "assembly-eval.schema.json").read_text(encoding="utf-8"))
    example = json.loads((SCHEMAS / "examples" / "assembly-eval.example.json").read_text(encoding="utf-8"))
    jsonschema.validate(example, eval_schema)
    assert example["result_hash"] == ev.result_hash(example)
    del example["metrics"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(example, eval_schema)
    ev.load_steps(SCHEMAS / "examples" / "assembly-steps.example.jsonl")


def test_shuffled_menu_keeps_the_default_and_is_seeded() -> None:
    from copperlint.chat import asm_prompt as ap

    card = floor_card(n_cands=4)
    menu = ap.build_menu(card)
    d = ap.default_index(card, menu)
    a, da = ev.shuffled(menu, d, "s1")
    b, db = ev.shuffled(menu, d, "s1")
    assert (a, da) == (b, db)
    assert [m.i for m in a] == list(range(len(menu)))
    assert sorted(m.text for m in a) == sorted(m.text for m in menu)
    assert a[da].text == menu[d].text


class ScriptedDecider(DecisionsChat):
    """A decision model without a network: ``(choice, confidence)`` per step."""

    def __init__(self, answers: list[tuple[str, float]]) -> None:
        super().__init__(ProviderConfig(provider="decisions", endpoint="http://127.0.0.1:9", model="decider"))
        self.answers = answers
        self.asked: list[tuple[str, str, dict[str, str]]] = []

    def choose(self, instructions: str, state: str, options: Mapping[str, str]) -> Decision:
        self.asked.append((instructions, state, dict(options)))
        choice, conf = self.answers.pop(0)
        return Decision(choice, {choice: conf}, conf, ChatReply("", "", [], 700, 1, {}))


def test_replay_with_a_decision_model_asks_once_per_step(tmp_path: Path) -> None:
    steps = _load(tmp_path)
    decider = ScriptedDecider([("0", 0.9), ("1", 0.3), ("9", 0.99), ("0", 0.8)])
    res = ev.replay(steps, decider, clock=Clock(), per_step=True, min_confidence=0.5)
    m = res["metrics"]
    assert (m["steps"], m["requests"], len(decider.asked)) == (4, 4, 4)
    assert [r["by"] for r in res["per_step"]] == ["model", "policy:unsure", "policy:invalid", "model"]
    assert m["abstain_rate"] == 0.25 and m["invalid_final_rate"] == 0.25
    assert m["tokens_in_mean"] == 700
    instructions, state, options = decider.asked[0]
    assert instructions.endswith(ap.DECIDE_QUESTION) and "JSON" not in instructions + state
    assert list(options) == ["0", "1", "2", "3"][: len(options)]
    jsonschema.validate(res, json.loads((SCHEMAS / "assembly-eval.schema.json").read_text(encoding="utf-8")))
