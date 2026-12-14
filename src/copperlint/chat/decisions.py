"""Decision models for the assembler: a model that returns probabilities over a fixed set of answers instead
of text (Perplexity's pplx-decider and the other models OpenRouter lists with the output ``decisions``).

Wire format: ``POST {endpoint}/decisions`` as OpenRouter (alpha) and NVIDIA's API
(``https://integrate.api.nvidia.com/v1``) serve it, the shape a local decision server may also speak::

    {"model": "...", "state": "<the step>", "questions": {"step": {"type": "choice",
     "instructions": "<how to choose>", "criteria": {"0": "<option 0>", "1": "..."}}}}
    -> {"answers": {"step": {"type": "choice", "choice": "1", "probabilities": {"0": 0.1, "1": 0.9},
        "confidence": 0.8}}, "usage": {"input_tokens": 900, "output_tokens": 3}}

A decision model writes no text and calls no tools, so it can only answer the assembler's numbered menu;
every other chat role needs a chat model. The model list comes from OpenRouter's
``GET /api/v1/models?output_modalities=decisions``, or ``GET {endpoint}/models`` on another server, where a
model that lists its ``supported_endpoints`` (NVIDIA) is kept only when one of them is ``/decisions``.
"""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from copperlint.chat.providers import ChatReply, _Recording, _sent  # pyright: ignore[reportPrivateUsage]
from copperlint.placer_agent.providers import ProviderConfig, ProviderError, estimate_tokens

JsonDict = dict[str, Any]

DEFAULT_ENDPOINT = "https://openrouter.ai/api/alpha"
QUESTION_ID = "step"
NOT_A_CHAT = (
    "a decision model answers only the assembler's numbered steps; it cannot chat or call tools. "
    "Pick a chat model for this role."
)


@dataclass(slots=True)
class Decision:
    choice: str
    """The option key the model put first."""
    probabilities: dict[str, float]
    """Every option key the reply gave a probability for."""
    confidence: float
    """The model's ``confidence``; when the reply has none, the probability of ``choice``."""
    reply: ChatReply
    """The request for the ledger and the token counts; ``text`` is the compact answer."""


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def answer_text(choice: str, probabilities: Mapping[str, float], confidence: float) -> str:
    """The compact form kept in the step log: ``{"choose": [1], "p": {...}, "confidence": 0.8}``."""
    head: JsonDict = {"choose": [int(choice)] if choice.isdigit() else choice}
    head["p"] = {k: round(v, 4) for k, v in sorted(probabilities.items(), key=lambda kv: (len(kv[0]), kv[0]))}
    head["confidence"] = round(confidence, 4)
    return json.dumps(head, separators=(",", ":"))


class DecisionsChat(_Recording):
    """``POST {endpoint}/decisions`` with one ``choice`` question."""

    name = "decisions"

    def __init__(self, cfg: ProviderConfig, *, require_model: bool = True) -> None:
        super().__init__(
            dataclasses.replace(cfg, endpoint=cfg.endpoint or DEFAULT_ENDPOINT), require_model=require_model
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"} if self._key else {}

    def _url(self) -> str:
        return self.endpoint if self.endpoint.endswith("/decisions") else self.endpoint + "/decisions"

    def chat(
        self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
    ) -> ChatReply:
        raise ProviderError(NOT_A_CHAT)

    def choose(self, instructions: str, state: str, options: Mapping[str, str]) -> Decision:
        """One ``choice`` question over ``options`` (key -> what the option does). Raises ``ProviderError``
        when the request fails, the model declines, or the reply names no option."""
        if not options:
            raise ProviderError("a decision needs at least one option")
        url = self._url()
        body: JsonDict = {
            "model": self.model,
            "state": state,
            "questions": {
                QUESTION_ID: {"type": "choice", "instructions": instructions, "criteria": dict(options)}
            },
        }
        headers = self._headers()
        doc = self._post(url, headers, body)
        answers = doc.get("answers")
        ans = answers.get(QUESTION_ID) if isinstance(answers, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if not isinstance(ans, dict):
            raise ProviderError(f"{url}: the reply has no answers.{QUESTION_ID}")
        a: JsonDict = dict(ans)  # pyright: ignore[reportUnknownArgumentType]
        if a.get("type") == "refusal":
            raise ProviderError(f"{url}: the model declined to answer this step")
        raw = a.get("probabilities")
        probs: dict[str, float] = {}
        if isinstance(raw, dict):
            for k, v in raw.items():  # pyright: ignore[reportUnknownVariableType]
                f = _num(v)
                if isinstance(k, str) and k in options and f is not None:
                    probs[k] = f
        choice = a.get("choice")
        if not isinstance(choice, str) or choice not in options:
            if not probs:
                raise ProviderError(f"{url}: the reply names no option of the step (choice {choice!r})")
            choice = max(sorted(probs), key=lambda k: probs[k])
        conf = _num(a.get("confidence"))
        if conf is None:
            conf = probs.get(choice, 0.0)
        usage: JsonDict = doc["usage"] if isinstance(doc.get("usage"), dict) else {}
        text = answer_text(choice, probs, conf)
        reply = ChatReply(
            text,
            "",
            [],
            _int(usage.get("input_tokens")) or estimate_tokens(instructions + state + json.dumps(options)),
            _int(usage.get("output_tokens")),
            _sent(url, headers, body),
        )
        return Decision(choice, probs, conf, reply)

    def _models_url(self) -> str:
        parts = urlsplit(self.endpoint)
        if parts.hostname == "openrouter.ai":
            return f"{parts.scheme}://{parts.netloc}/api/v1/models?output_modalities=decisions"
        base = self.endpoint[: -len("/decisions")] if self.endpoint.endswith("/decisions") else self.endpoint
        return base + "/models"

    def list_models(self) -> list[str]:
        doc = self._get(self._models_url(), self._headers())
        rows = doc.get("data")
        names: list[str] = []
        for r in rows if isinstance(rows, list) else []:  # pyright: ignore[reportUnknownVariableType]
            if not isinstance(r, dict) or not r.get("id"):  # pyright: ignore[reportUnknownMemberType]
                continue
            ends = r.get("supported_endpoints")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(ends, list) and not any(
                isinstance(e, str) and e.rstrip("/").endswith("/decisions")
                for e in ends  # pyright: ignore[reportUnknownVariableType]
            ):
                continue
            names.append(str(r["id"]))  # pyright: ignore[reportUnknownArgumentType]
        return sorted(set(names))
