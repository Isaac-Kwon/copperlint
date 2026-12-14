"""The decision model server in scripts/decider_server.py with a fake model, called by copperlint's own
decision model client. No GPU, no torch, no network beyond this machine."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from copperlint.chat.decisions import DecisionsChat
from copperlint.placer_agent.providers import ProviderConfig, ProviderError

ROOT = Path(__file__).resolve().parents[2]
JsonDict = dict[str, Any]


def _script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ds = _script("decider_server")
MODEL = "perplexity-ai/pplx-decider-v1.3"


class FakeModel:
    """Answers every choice question with its last option, as pplx_decider's ``decide`` shapes a response."""

    def __init__(self) -> None:
        self.requests: list[JsonDict] = []

    def __call__(self, request: JsonDict) -> JsonDict:
        self.requests.append(request)
        if request["state"] == "too long":
            raise OverflowError("one question with the state is longer than max_length")
        answers: JsonDict = {}
        for qid, q in request["questions"].items():
            if q.get("type") != "choice":
                raise ValueError(f"question {qid}: only choice in this fake")
            keys = list(q["criteria"])
            probs = {k: (0.7 if k == keys[-1] else 0.3 / max(1, len(keys) - 1)) for k in keys}
            answers[qid] = {"type": "choice", "choice": keys[-1], "probabilities": probs, "confidence": 0.55}
        return {"answers": answers, "usage": {"input_tokens": 120, "output_tokens": 0, "sequences": 1}}


def _serve(key: str = "") -> Iterator[tuple[str, FakeModel]]:
    model = FakeModel()
    server = ds.Server(("127.0.0.1", 0), model, MODEL, key, quiet=True)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", model
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def served() -> Iterator[tuple[str, FakeModel]]:
    yield from _serve()


@pytest.fixture
def keyed() -> Iterator[tuple[str, FakeModel]]:
    yield from _serve("sk-local")


def _post(url: str, body: Any, key: str = "") -> tuple[int, JsonDict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_copperlints_client_gets_a_decision_and_the_model_list(served: tuple[str, FakeModel]) -> None:
    url, model = served
    client = DecisionsChat(ProviderConfig(provider="decisions", endpoint=url, model=MODEL))
    dec = client.choose("Which option?", "Step 3 stage ...", {"0": "accept", "1": "retry"})
    assert (dec.choice, dec.confidence, dec.probabilities) == ("1", 0.55, {"0": 0.3, "1": 0.7})
    assert dec.reply.input_tokens == 120
    assert model.requests == [
        {
            "state": "Step 3 stage ...",
            "questions": {
                "step": {
                    "type": "choice",
                    "instructions": "Which option?",
                    "criteria": {"0": "accept", "1": "retry"},
                }
            },
        }
    ]
    assert client.list_models() == [MODEL]
    v1 = DecisionsChat(ProviderConfig(provider="decisions", endpoint=url + "/v1", model=MODEL))
    assert v1.choose("I", "S", {"a": "x"}).choice == "a"


@pytest.mark.parametrize(
    ("body", "status", "said"),
    [
        (
            {"model": "other", "state": "s", "questions": {"q": {"type": "choice", "criteria": {"a": None}}}},
            400,
            "serves",
        ),
        ({"state": "s", "questions": {}}, 400, "non-empty"),
        ({"questions": {"q": {"type": "choice", "criteria": {"a": None}}}}, 400, "state is required"),
        (
            {"state": "s", "questions": {"q": {"type": "choice", "criteria": {"a": None}}}, "mode": "x"},
            400,
            "unknown fields mode",
        ),
        ({"state": "s", "questions": {"q": {"type": "noul"}}}, 400, "only choice"),
        (
            {"state": "too long", "questions": {"q": {"type": "choice", "criteria": {"a": None}}}},
            413,
            "max_length",
        ),
        ([1, 2], 400, "JSON object"),
    ],
)
def test_bad_requests_get_an_error_the_client_can_show(
    served: tuple[str, FakeModel], body: Any, status: int, said: str
) -> None:
    url, _ = served
    code, doc = _post(url + "/decisions", body)
    assert code == status and said in doc["error"]["message"]


def test_a_key_is_required_when_the_server_has_one(keyed: tuple[str, FakeModel]) -> None:
    url, model = keyed
    body = {"state": "s", "questions": {"q": {"type": "choice", "criteria": {"a": None}}}}
    assert _post(url + "/decisions", body)[0] == 401
    assert _post(url + "/decisions", body, "sk-wrong")[0] == 401
    assert _post(url + "/decisions", body, "sk-local")[0] == 200
    plain = DecisionsChat(ProviderConfig(provider="decisions", endpoint=url, model=MODEL))
    with pytest.raises(ProviderError, match="HTTP 401"):
        plain.list_models()
    good = DecisionsChat(ProviderConfig(provider="decisions", endpoint=url, model=MODEL, api_key="sk-local"))
    assert good.list_models() == [MODEL] and len(model.requests) == 1


def test_health_and_unknown_routes(served: tuple[str, FakeModel]) -> None:
    url, _ = served
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url + "/health", timeout=10) as resp:
        assert json.loads(resp.read()) == {"status": "ok", "model": MODEL, "served": 0}
    assert _post(url + "/chat/completions", {})[0] == 404


def test_a_server_on_every_network_without_a_key_is_refused_nothing_but_warned(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*a: Any, **k: Any) -> Any:
        raise RuntimeError("no GPU here")

    monkeypatch.setattr(ds, "load_decider", refuse)
    assert ds.main(["--host", "0.0.0.0"]) == 2
    err = capsys.readouterr().err
    assert "no key" in err and "could not be loaded: RuntimeError: no GPU here" in err
    monkeypatch.delenv("DECIDER_KEY", raising=False)
    assert ds.main(["--key-env", "DECIDER_KEY"]) == 2
    assert "DECIDER_KEY is not set" in capsys.readouterr().err
